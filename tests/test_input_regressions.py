import unittest
import pandas as pd
from tracker.live import trade_change, apply_live_revenue


class LiveTests(unittest.TestCase):
    def setUp(self):
        self.df = pd.DataFrame({"ticker":["A","B"], "annual_revenue_bn":[10.,20.],
                                "revenue_period":["FY ended Jan 2025","2024 (EUR 18bn at 1.1)"]}, index=[1,1])
        self.series = pd.DataFrame({"date":pd.date_range("2021-10-01", periods=36, freq="MS"),
                                    "value":[10.]*24 + [20.]*12})

    def test_old_data_cannot_replace_saved_figures(self):
        rev = {"value":1e9, "unit":"USD", "end":"2023-12-31"}
        pd.testing.assert_frame_equal(apply_live_revenue(self.df, {"A":rev, "B":rev}, 1.1), self.df)

    def test_update_is_positional(self):
        rev = {"value":3e9, "unit":"USD", "end":"2026-01-30"}
        out = apply_live_revenue(self.df, {"A":rev}, None)
        self.assertEqual(out.annual_revenue_bn.tolist(), [3.,20.])
        self.assertEqual(out.index.tolist(), [1,1])

    def test_bad_conversion_or_unknown_currency(self):
        for unit in ["EUR", "GBP"]:
            rev = {"value":3e9, "unit":unit, "end":"2026-01-30"}
            pd.testing.assert_frame_equal(apply_live_revenue(self.df, {"A":rev}, float("inf")), self.df)

    def test_missing_or_duplicated_month(self):
        for i in [1, 29]:
            self.assertIsNone(trade_change(self.series.drop(i)))
            self.assertIsNone(trade_change(pd.concat([self.series,self.series.iloc[[i]]])))

    def test_dates_are_sorted_before_windowing(self):
        self.assertEqual(trade_change(self.series.iloc[::-1])["change"], 1.)


class ContactTests(unittest.TestCase):
    def test_no_requests_without_a_usable_contact(self):
        import os
        from unittest.mock import patch, Mock
        from tracker.live import fetch_sec_revenue
        requests = Mock()
        with patch.dict("sys.modules", {"requests": requests}):
            for bad in ("", "name only", "line@one\nline two"):
                with patch.dict(os.environ, {"SEC_USER_AGENT":bad}):
                    self.assertIsNone(fetch_sec_revenue("NVDA"))
        requests.get.assert_not_called()

    def test_configured_identity_is_used_for_sec_only(self):
        import os
        from unittest.mock import patch, Mock
        from tracker.live import fetch_sec_revenue
        requests = Mock()
        requests.get.return_value.json.return_value = {}
        contact = "Example team reports@example.invalid"
        with patch.dict("sys.modules", {"requests": requests}), patch.dict(os.environ, {"SEC_USER_AGENT":contact}):
            fetch_sec_revenue("NVDA")
        self.assertEqual(requests.get.call_args.kwargs["headers"]["User-Agent"], contact)
