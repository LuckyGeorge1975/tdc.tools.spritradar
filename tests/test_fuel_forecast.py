import tempfile
import unittest
from datetime import date, datetime, time, timedelta
from pathlib import Path

from publish import reconcile_prices, region_forecast
from server import BERLIN
from tankerkoenig_csv import historical_samples


def moment(day, hour):
    return int(datetime.combine(day, time(hour), BERLIN).timestamp())


class FuelForecastTest(unittest.TestCase):
    today = date(2026, 11, 6)
    stations = [{"id": "one", "price": 1.65}]

    def snapshots(self, days, daily_price):
        snapshots = []
        for index in range(days, 0, -1):
            day = self.today - timedelta(days=index)
            row = dict(id="one", isOpen=True, e10=daily_price(day))
            for hour in (8, 18):
                snapshots.append(dict(observed=moment(day, hour), rows=[row]))
        return snapshots

    def test_reconciles_duplicates_and_keeps_transaction_time(self):
        sample = dict(observed=moment(self.today - timedelta(days=1), 8),
                      rows=[dict(id="one", isOpen=True, e10=1.65), dict(id="one", isOpen=True, e10=1.65)])
        history = reconcile_prices([sample, sample])
        self.assertEqual(len(history), 1)
        self.assertEqual(len(history[0]["rows"]), 1)
        later = self.today + timedelta(days=1)
        result = region_forecast(history, self.stations, "e10", moment(later, 4))
        self.assertEqual(result["mode"], "baseline")
        self.assertEqual(result["historyDays"], 0)
        self.assertEqual(result["points"][0]["date"], (later + timedelta(days=1)).isoformat())
        self.assertEqual([point["price"] for point in result["points"]], [1.65] * 7)

    def test_weekday_model_must_improve_on_out_of_sample_prices(self):
        weekly = region_forecast(self.snapshots(35, lambda day: 1.55 + day.weekday() * .02), self.stations,
                                 "e10", moment(self.today, 4))
        self.assertEqual(weekly["mode"], "history")
        self.assertLess(weekly["validation"]["mae"], weekly["validation"]["baselineMae"])
        constant = region_forecast(self.snapshots(35, lambda _: 1.65), self.stations, "e10", moment(self.today, 4))
        self.assertEqual(constant["mode"], "baseline")
        insufficient = region_forecast(self.snapshots(16, lambda day: 1.55 + day.weekday() * .02), self.stations,
                                       "e10", moment(self.today, 4))
        self.assertIsNone(insufficient["validation"])

    def test_csv_uses_only_changes_known_at_sampling_time_and_resets_after_gap(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            folder = root / "prices" / "2026" / "11"
            folder.mkdir(parents=True)
            header = "date,station_uuid,diesel,e5,e10\n"
            (folder / "2026-11-02-prices.csv").write_text(header + "2026-11-02 20:00:00+01,one,1.52,1.69,1.61\n")
            (folder / "2026-11-03-prices.csv").write_text(header + "2026-11-03 09:00:00+01,one,1.52,1.69,1.63\n"
                                                             "2026-11-03 17:00:00+01,one,1.52,1.69,0\n")
            (folder / "2026-11-05-prices.csv").write_text(header + "2026-11-05 09:00:00+01,other,1.52,1.69,1.63\n")
            samples = historical_samples(root, {"one"}, date(2026, 11, 3), self.today)
            self.assertEqual([sample["observed"] for sample in samples],
                             [moment(date(2026, 11, 3), hour) for hour in (8, 18)])
            self.assertEqual([sample["rows"][0]["e10"] for sample in samples], [1.61, None])


if __name__ == "__main__":
    unittest.main()
