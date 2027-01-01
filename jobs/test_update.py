import datetime as dt
import unittest

import update as u
import vault

CFG = {"salt": "AAECAwQFBgcICQoLDA0ODw==", "iterations": 1000}
JAN = {"name": "January price cap", "from": "2027-01-01", "eu": 32.11, "es": 61.59, "gu": 10.89, "gs": 29.73}
MARKET = lambda: {"cap": dict(JAN), "caps": [{"from": "2027-01-01", "typ": 2166, "st": "confirmed"},
                                             {"from": "2027-04-01", "typ": 2151, "st": "forecast"},
                                             {"from": "2027-07-01", "typ": 1959, "st": "forecast"}]}
STATE = {"app/settings": {"usage": {"e": 3000, "g": 9000}, "plan": {"name": "Old", "end": "2027-01-12", "eu": ""},
                          "net": {"end": "2027-02-01"}},
         "offers/a": {"name": "Fix A", "eu": 26, "es": 60, "gu": 8, "gs": 30, "seen": "2026-12-31"}}
EMPTY = lambda: {"d": {}, "h": {}, "sent": []}


class Tests(unittest.TestCase):
    def test_vault_round_trip_and_wrong_key(self):
        box = vault.seal({"a": "£"}, vault.derive(" pass ", CFG))
        self.assertEqual(vault.unseal(box, vault.derive("pass", CFG)), {"a": "£"})
        with self.assertRaises(Exception):
            vault.unseal(box, vault.derive("other", CFG))

    def test_cap_feed_and_rebase(self):
        feed = {"period": {"effectiveFrom": "2027-04-01"}, "data": {"regions": [{"slug": "yorkshire",
                "electricity": {"unitRatePencePerKwh": 32.0, "standingChargePencePerDay": 70.0, "typicalAnnualCostGbp": 1000},
                "gas": {"unitRatePencePerKwh": 10.5, "standingChargePencePerDay": 30.0}}]}}
        m, new = MARKET(), u.read_cap(feed, "yorkshire")
        self.assertEqual(new["name"], "April price cap")
        self.assertTrue(u.update_cap(m, new))
        self.assertEqual([c["from"] for c in m["caps"]], ["2027-04-01", "2027-07-01"])
        self.assertFalse(u.update_cap(m, JAN))

    def test_bad_cap_feed_is_refused(self):
        with self.assertRaises(ValueError):
            u.number({"unitRate": 900}, "unit", 5, 100)

    def test_days(self):
        use, today = EMPTY(), dt.date(2027, 1, 5)
        u.store_days(use, {"2027-01-04": {"e": [.2] * 48, "g": [.5] * 48}, "2027-01-05": {"e": [.2] * 20 + [0] * 28}}, today)
        self.assertEqual(use["d"]["2027-01-04"], [9.6, 24.0, 1])
        self.assertEqual(use["d"]["2027-01-05"][2], 0)
        u.store_days(use, {"2027-01-04": {"e": [.2] * 10 + [0] * 38}}, today)
        self.assertEqual(use["d"]["2027-01-04"][0], 9.6)

    def test_history_is_requested_until_filled(self):
        use = EMPTY()
        self.assertEqual(u.days_back(use), 90)
        use["d"] = {str(i): [1, 1, 1] for i in range(59)}
        self.assertEqual(u.days_back(use), 90)
        use["d"]["x"] = [1, 1, 1]
        self.assertEqual(u.days_back(use), 9)

    def keys(self, today, use=None, state=STATE):
        return [a[0] for a in u.alerts(state, use or EMPTY(), MARKET(), today)]

    def test_alert_dates(self):
        self.assertEqual(self.keys(dt.date(2026, 12, 31)), ["end14-2027-01-12"])
        self.assertIn("end0-2027-01-12", self.keys(dt.date(2027, 1, 12)))
        self.assertIn("net30-2027-02-01", self.keys(dt.date(2027, 1, 12)))
        self.assertIn("cap-2027-01-01", self.keys(dt.date(2027, 1, 1)))

    def test_spike_gap_and_month(self):
        use = EMPTY()
        for i in range(31):
            use["d"][str(dt.date(2027, 1, 1) + dt.timedelta(days=i))] = [10, 30, 1]
        use["d"]["2027-01-31"] = [25, 30, 1]
        k = self.keys(dt.date(2027, 2, 1), use)
        self.assertIn("spike0-2027-01-31", k)
        self.assertIn("month-2027-01", k)
        self.assertIn("gap-2027-01-31", self.keys(dt.date(2027, 2, 6), use))

    def test_import_survives_failed_chunks(self):
        today = dt.datetime.now(u.LONDON).date()
        noon = lambda d: int(dt.datetime.combine(d, dt.time(12), u.UTC).timestamp())

        def fake(url, head=None, body=None):
            if url.endswith("/auth"):
                return {"valid": True, "token": "t"}
            if url.endswith("/virtualentity"):
                return [{"veId": "v"}]
            if url.endswith("/resources"):
                return {"resources": [{"classifier": "electricity.consumption", "resourceId": "r", "baseUnit": "kWh"}]}
            first = dt.date.fromisoformat(url.split("from=")[1][:10])
            if first >= today - dt.timedelta(days=2):
                return {"data": [[noon(first), .5]]}
            raise u.urllib.error.HTTPError(url, 400, "bad", {}, None)

        real, u.fetch = u.fetch, fake
        try:
            use = EMPTY()
            self.assertTrue(u.pull_meter("a", "b", use, today))
            self.assertEqual(use["d"][str(today)], [.5, 0, 0])
            self.assertEqual(len(use["d"]), 3)
            self.assertFalse(use["gas"])
        finally:
            u.fetch = real

    def test_confirmed_next_tariff(self):
        s = {**STATE, "app/settings": {**STATE["app/settings"], "net": {}, "next": {
            "name": "New", "start": "2027-01-20", "end": "2028-01-19", "eu": 26, "es": 60, "gu": 8, "gs": 30, "fee": 50}}}
        keys = lambda d: [k for k in self.keys(d, state=s) if not k.startswith("cap")]
        self.assertEqual(keys(dt.date(2027, 1, 11)), [])
        self.assertEqual(keys(dt.date(2027, 1, 19)), ["start-tomorrow-2027-01-20"])
        self.assertEqual(keys(dt.date(2027, 1, 20)), ["start-today-2027-01-20"])
        self.assertEqual(keys(dt.date(2027, 12, 5)), ["end49-2028-01-19"])

    def test_clock_change(self):
        s = {"app/settings": {"heat": {"wk": []}}}
        self.assertEqual(self.keys(dt.date(2027, 3, 28), state=s), ["clock-2027-03-28"])
        self.assertEqual(self.keys(dt.date(2027, 3, 21), state=s), [])

    def test_shape(self):
        self.assertEqual(u.shape(STATE, "e"), u.WE)
        year = {f"bills/{m}": {"from": f"2026-{m:02}-01", "to": f"2026-{m:02}-28", "ek": 560 if m in (1, 2, 12) else 280}
                for m in range(1, 13)}
        s = u.shape(year, "e")
        self.assertAlmostEqual(sum(s), 1)
        self.assertAlmostEqual(s[0] / s[6], 2)

    def test_empty_state(self):
        self.assertEqual(u.alerts({}, EMPTY(), MARKET(), dt.date(2027, 3, 1)), [])


if __name__ == "__main__":
    unittest.main()
