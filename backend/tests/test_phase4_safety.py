"""Automated safety test suite covering Phase 3 & Phase 4 critical invariants."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from adapters.kalshi_plugin import (
    KalshiPlugin,
    price_to_cents,
    sign_kalshi_request,
    size_usd_to_contracts,
)
from adapters.models import (
    MarketType,
    OrderRequest,
    Position,
    PositionStatus,
    TradeSide,
    TradingMode,
    utc_now_iso,
)
from adapters.polymarket_plugin import (
    PolymarketMarketSnapshot,
    _compute_hours_to_expiry,
    _parse_json_list,
)
from agents.trigger import evaluate_polymarket_trigger
from core.alpaca_broker import (
    AlpacaBroker,
    to_alpaca_crypto_symbol,
    to_alpaca_position_symbol,
)
from core.auth import issue_token, verify_password, verify_token
from core.database import Database
from core.event_bus import EventBus
from core.live_broker import ExchangeSnapshot, ExternalPosition, LiveBroker
from core.notifier import TelegramNotifier
from core.reconciler import ExchangeReconciler
from core.risk_manager import RiskConfig, evaluate_trade_risk
from scripts.backup_sqlite import backup_sqlite


class Phase4SafetyTests(unittest.IsolatedAsyncioTestCase):
    def test_polymarket_parsers_and_trigger(self) -> None:
        self.assertEqual(_parse_json_list('["Yes", "No"]'), ["Yes", "No"])
        self.assertEqual(_parse_json_list("invalid-json"), [])
        self.assertIsNone(_compute_hours_to_expiry(None))

        illiquid = PolymarketMarketSnapshot(
            market_id="1",
            slug="test",
            question="Will X happen?",
            yes_token_id="y",
            no_token_id="n",
            yes_price=0.52,
            no_price=0.48,
            spread=0.01,
            volume_24h=5000.0,
            liquidity=2000.0,
            end_date=None,
            hours_to_expiry=48.0,
            news_headlines=[],
            updated_at=utc_now_iso(),
        )
        res = evaluate_polymarket_trigger(
            illiquid, min_liquidity_usd=10000.0, force=False,
            now_monotonic=1000.0, last_analyzed_at=None, last_yes_price=None,
            cooldown_sec=1800.0, min_price_move=0.02,
        )
        self.assertFalse(res.should_wake_llm)
        forced = evaluate_polymarket_trigger(
            illiquid, min_liquidity_usd=10000.0, force=True,
            now_monotonic=1000.0, last_analyzed_at=None, last_yes_price=None,
            cooldown_sec=1800.0, min_price_move=0.02,
        )
        self.assertTrue(forced.should_wake_llm)

        liquid = PolymarketMarketSnapshot(
            market_id="2", slug="liq", question="Will Y happen?",
            yes_token_id="y", no_token_id="n", yes_price=0.52, no_price=0.48,
            spread=0.01, volume_24h=50000.0, liquidity=25000.0, end_date=None,
            hours_to_expiry=48.0, news_headlines=[], updated_at=utc_now_iso(),
        )
        # Within 30m cooldown and <2% move -> skipped for $0
        cooled = evaluate_polymarket_trigger(
            liquid, min_liquidity_usd=10000.0, force=False,
            now_monotonic=1500.0, last_analyzed_at=1000.0, last_yes_price=0.51,
            cooldown_sec=1800.0, min_price_move=0.02,
        )
        self.assertFalse(cooled.should_wake_llm)
        # Within 30m cooldown but >=2% price jump -> wakes LLM immediately
        jumped = evaluate_polymarket_trigger(
            liquid, min_liquidity_usd=10000.0, force=False,
            now_monotonic=1500.0, last_analyzed_at=1000.0, last_yes_price=0.49,
            cooldown_sec=1800.0, min_price_move=0.02,
        )
        self.assertTrue(jumped.should_wake_llm)
        # Past 30m cooldown -> wakes LLM
        expired_cd = evaluate_polymarket_trigger(
            liquid, min_liquidity_usd=10000.0, force=False,
            now_monotonic=2900.0, last_analyzed_at=1000.0, last_yes_price=0.52,
            cooldown_sec=1800.0, min_price_move=0.02,
        )
        self.assertTrue(expired_cd.should_wake_llm)

    def test_dual_market_exposure_and_binary_bounds(self) -> None:
        cfg = RiskConfig(10.0, 50.0, 5.0, 2.0, 3)

        bad_tp = evaluate_trade_risk(
            MarketType.POLYMARKET, "PM-1", 50.0, 0.55, 0.40, 1.05, 5.0,
            1000.0, 1000.0, 1000.0, 0.0, 0, [], cfg,
        )
        self.assertFalse(bad_tp.approved)

        open_cex = [
            Position(
                id="p1", client_order_id="c1", market=MarketType.CEX, symbol="BTC/USDT",
                title="BTC", side=TradeSide.BUY, entry_price=100.0, current_price=100.0,
                size_usd=460.0, stop_loss=90.0, take_profit=120.0, pnl_usd=0.0, pnl_pct=0.0,
                status=PositionStatus.OPEN, opened_at=utc_now_iso(), closed_at=None, expires_at=None,
            )
        ]
        blocked_exp = evaluate_trade_risk(
            MarketType.POLYMARKET, "PM-2", 50.0, 0.55, 0.40, 0.75, 5.0,
            540.0, 1000.0, 1000.0, 0.0, 0, open_cex, cfg,
        )
        self.assertFalse(blocked_exp.approved)

    async def test_daily_llm_cost_rollover_and_backup(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "desk.db"
            db = Database(db_path)
            await db.connect(1000.0)
            await db.add_llm_cost(1.80)
            _, _, before = await db.get_account_state()
            self.assertAlmostEqual(before, 1.80, places=2)

            conn = db._require_conn()
            await conn.execute(
                "UPDATE account_state SET daily_llm_date = ? WHERE id = 1",
                ("2020-01-01",),
            )
            await conn.commit()

            _, _, after = await db.get_account_state()
            self.assertEqual(after, 0.0)

            backup_file = backup_sqlite(db_path, Path(td) / "backups", keep_last=5)
            self.assertTrue(backup_file.exists())
            self.assertGreater(backup_file.stat().st_size, 0)
            await db.close()

    async def test_live_broker_locks_and_reconciler_orphan_detection(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = Database(Path(td) / "live.db")
            await db.connect(1000.0)
            bus = EventBus(db)
            notifier = TelegramNotifier("", "")

            with self.assertRaises(RuntimeError):
                LiveBroker(db, bus, notifier, TradingMode.LIVE, "binanceus", "k", "s", "", False, "")

            with self.assertRaises(RuntimeError):
                LiveBroker(db, bus, notifier, TradingMode.TESTNET, "binanceus", "", "", "", False, "")

            lb = LiveBroker(
                db, bus, notifier, TradingMode.TESTNET, "binanceus", "k", "s", "", False, ""
            )
            with self.assertRaises(RuntimeError):
                await lb.place_order(
                    OrderRequest(
                        client_order_id="ord_pm", market=MarketType.POLYMARKET, symbol="PM-1",
                        title="PM", side=TradeSide.YES, entry_price=0.5, size_usd=20.0,
                        stop_loss=0.35, take_profit=0.75, reason="test", expires_at=None,
                    )
                )

            paused_calls: list[tuple[bool, str]] = []

            async def fake_pause(paused: bool, source: str) -> None:
                paused_calls.append((paused, source))

            async def fake_fetch(symbols: list[str]) -> ExchangeSnapshot:
                return ExchangeSnapshot(
                    free_quote_usd=920.0,
                    asset_totals={"USDT": 920.0},
                    open_order_client_ids=["ord_orphan_sl"],
                    open_order_symbols=["BTC/USDT"],
                )

            lb.fetch_exchange_state = fake_fetch  # type: ignore[method-assign]
            reconciler = ExchangeReconciler(db, bus, lb, notifier, ["BTC/USDT"], fake_pause)
            warnings = await reconciler.reconcile()
            self.assertEqual(len(warnings), 1)
            self.assertEqual(paused_calls, [(True, "Reconciler 對帳異常")])
            bal, _, _ = await db.get_account_state()
            self.assertEqual(bal, 920.0)

            await lb.close()
            await db.close()

    def test_hmac_dashboard_auth(self) -> None:
        secret = "test-secret-key"
        self.assertTrue(verify_password("mypass", "mypass"))
        self.assertFalse(verify_password("wrong", "mypass"))

        valid_token = issue_token(secret, ttl_seconds=60)
        self.assertTrue(verify_token(valid_token, secret))
        self.assertFalse(verify_token(valid_token, "other-secret"))

        expired_token = issue_token(secret, ttl_seconds=-10)
        self.assertFalse(verify_token(expired_token, secret))

    async def test_alpaca_broker_symbol_mapping_locks_and_reconcile(self) -> None:
        self.assertEqual(to_alpaca_crypto_symbol("BTC/USDT"), "BTC/USD")
        self.assertEqual(to_alpaca_position_symbol("ETH/USDT"), "ETHUSD")

        with tempfile.TemporaryDirectory() as td:
            db = Database(Path(td) / "alpaca.db")
            await db.connect(1000.0)
            bus = EventBus(db)
            notifier = TelegramNotifier("", "")

            # Live lock without LIVE_TRADING_CONFIRM=YES
            with self.assertRaises(RuntimeError):
                AlpacaBroker(db, bus, notifier, TradingMode.LIVE, "k", "s", "")

            # Missing API key lock
            with self.assertRaises(RuntimeError):
                AlpacaBroker(db, bus, notifier, TradingMode.TESTNET, "", "", "")

            ab = AlpacaBroker(db, bus, notifier, TradingMode.TESTNET, "pk", "ps", "")
            self.assertEqual(ab.broker_label, "alpaca-paper")

            paused_calls: list[tuple[bool, str]] = []

            async def fake_pause(paused: bool, source: str) -> None:
                paused_calls.append((paused, source))

            async def fake_fetch(symbols: list[str]) -> ExchangeSnapshot:
                return ExchangeSnapshot(
                    free_quote_usd=100000.0,
                    asset_totals={"USD": 100000.0},
                    open_order_client_ids=[],
                    open_order_symbols=[],
                )

            ab.fetch_exchange_state = fake_fetch  # type: ignore[method-assign]

            async def fake_alpaca_pos() -> list[ExternalPosition]:
                return [
                    ExternalPosition(
                        market=MarketType.CEX, symbol="SOL/USDT", title="Alpaca SOL",
                        side=TradeSide.BUY, entry_price=150.0, current_price=155.0,
                        size_usd=3000.0, pnl_usd=100.0, pnl_pct=3.33,
                        stop_loss=145.5, take_profit=157.5, expires_at=None,
                    )
                ]

            ab.fetch_open_positions_detail = fake_alpaca_pos  # type: ignore[method-assign]
            rec = ExchangeReconciler(db, bus, ab, notifier, ["BTC/USDT"], fake_pause)
            warnings = await rec.reconcile()
            self.assertEqual(warnings, [])
            self.assertEqual(paused_calls, [])
            bal, _, _ = await db.get_account_state()
            self.assertEqual(bal, 100000.0)
            synced = await db.list_open_positions()
            self.assertEqual(len(synced), 1)
            self.assertEqual(synced[0].symbol, "SOL/USDT")

            await ab.close()
            await db.close()

    async def test_kalshi_plugin_signing_cents_and_live_lock(self) -> None:
        from cryptography.hazmat.primitives.asymmetric import rsa

        self.assertEqual(price_to_cents(0.52), 52)
        self.assertEqual(price_to_cents(0.001), 1)
        self.assertEqual(price_to_cents(1.2), 99)
        self.assertEqual(size_usd_to_contracts(50.0, 0.25), 200)

        # Live lock without LIVE_TRADING_CONFIRM=YES
        with self.assertRaises(RuntimeError):
            KalshiPlugin("live", "key-id", "", "", 10.0)

        # Demo plugin without key loads cleanly in read-only mode
        kp = KalshiPlugin("demo", "", "", "", 10.0)
        self.assertFalse(kp.can_trade)
        self.assertEqual(kp.label, "Kalshi 模擬盤")
        await kp.close()

        # RSA-PSS signature returns non-empty base64 string
        ephemeral_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        sig = sign_kalshi_request(ephemeral_key, "1700000000000", "POST", "/trade-api/v2/portfolio/orders")
        self.assertTrue(len(sig) > 40)

    def test_binomial_and_black_scholes_binary_pricer(self) -> None:
        from agents.binary_pricer import (
            compute_annualized_vol_from_closes,
            parse_crypto_price_question,
            price_binary_option,
        )

        q1 = parse_crypto_price_question("Will Bitcoin be above $90,000 on Dec 31?")
        self.assertIsNotNone(q1)
        assert q1 is not None
        self.assertEqual(q1.symbol, "BTC/USDT")
        self.assertEqual(q1.direction, "above")
        self.assertEqual(q1.strike_price, 90000.0)

        q2 = parse_crypto_price_question("Will ETH drop below $2.5k before Friday?")
        self.assertIsNotNone(q2)
        assert q2 is not None
        self.assertEqual(q2.symbol, "ETH/USDT")
        self.assertEqual(q2.direction, "below")
        self.assertEqual(q2.strike_price, 2500.0)

        self.assertIsNone(parse_crypto_price_question("Will the Fed cut rates in May?"))

        # Binomial tree and Black-Scholes must closely agree (< 0.015 difference)
        res_itm = price_binary_option(
            spot_price=92000.0,
            strike_price=90000.0,
            hours_to_expiry=24.0,
            annual_vol=0.60,
            direction="above",
            market_yes_price=0.55,
            min_edge_pct=4.0,
            steps=100,
        )
        self.assertLess(abs(res_itm.binomial_yes_prob - res_itm.bs_yes_prob), 0.015)
        self.assertGreater(res_itm.fair_yes_prob, 0.70)
        self.assertEqual(res_itm.recommended_side, "YES")

        # Realized vol stays clamped inside [0.25, 2.50]
        vol = compute_annualized_vol_from_closes([100.0, 101.0, 99.5, 100.8, 102.1, 101.2, 103.0])
        self.assertGreaterEqual(vol, 0.25)
        self.assertLessEqual(vol, 2.50)


if __name__ == "__main__":
    unittest.main()
