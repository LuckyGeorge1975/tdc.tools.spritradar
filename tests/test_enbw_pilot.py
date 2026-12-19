import unittest
from datetime import datetime, timezone

from enbw_pilot import STATUS, TABLE, static_matches, status_samples
from publish import ev_site

OBSERVED = 1797680000
AT = datetime.fromtimestamp(OBSERVED, timezone.utc).isoformat()
EVSES = ("DE*EBW*E917303*1", "DE*EBW*E917303*2")
REGISTER = [{
    "id": "bnetza-1152820", "name": "EnBW mobility+", "total": 2,
    "evseIds": list(EVSES), "powersKw": [150], "distance": 1.0,
}]


def static_payload(ids=EVSES):
    points = [{"aegiElectricChargingPoint": {
        "idG": f"point-{index}", "externalIdentifier": [{
            "identifier": evse.replace("*", ""),
            "typeOfIdentifier": {"value": "extendedG", "extendedValueG": "evseId"},
        }], "availableChargingPower": [150_000],
    }} for index, evse in enumerate(ids)]
    return {"payload": {TABLE: {"energyInfrastructureTable": [{
        "idG": "table", "versionG": "1", "energyInfrastructureSite": [{
            "idG": "site", "energyInfrastructureStation": [{"idG": "station", "refillPoint": points}],
        }],
    }]}}}


def status_payload(states=(), table_version="1"):
    points = [{"aegiElectricChargingPointStatus": {
        "reference": {"idG": f"point-{index}"},
        "lastUpdated": AT, "status": {"value": value},
    }} for index, value in states]
    return {"messageContainer": {"payload": [{STATUS: {
        "publicationTime": AT,
        "tableReference": [{"idG": "table", "versionG": table_version}],
        "energyInfrastructureSiteStatus": [{
            "reference": {"idG": "site"}, "energyInfrastructureStationStatus": [{
                "reference": {"idG": "station"}, "refillPointStatus": points,
            }],
        }],
    }}]}}


class EnbwPilotTest(unittest.TestCase):
    def test_exact_join_and_publication(self):
        matches = static_matches(static_payload(), REGISTER)
        self.assertEqual(len(matches), 2)
        samples = list(status_samples([status_payload([(0, "available"), (1, "charging")])], matches, OBSERVED))
        observed, rows = samples[0]
        self.assertEqual(observed, OBSERVED)
        self.assertEqual((rows[0]["free"], rows[0]["occupied"]), (1, 1))
        self.assertEqual(rows[0]["freePowersKw"], [150])
        published = ev_site([], REGISTER, OBSERVED, [{"observed": observed, "rows": rows}])
        self.assertEqual(len(published), 1)
        self.assertEqual(published[0]["source"], "enbw")
        self.assertNotIn("evseIds", published[0])
        self.assertEqual(published[0]["sampled"], OBSERVED)

    def test_delta_leaves_missing_points_unknown(self):
        matches = static_matches(static_payload(), REGISTER)
        _, rows = next(status_samples([status_payload([(0, "reserved")])], matches, OBSERVED))
        self.assertEqual((rows[0]["free"], rows[0]["occupied"], rows[0]["reserved"]), (0, 0, 1))
        self.assertEqual(rows[0]["total"], 2)

    def test_wrong_table_and_conflicting_updates_are_not_available(self):
        matches = static_matches(static_payload(), REGISTER)
        wrong = status_payload([(0, "available")], "other")
        self.assertEqual(list(status_samples([wrong], matches, OBSERVED)), [(OBSERVED, [])])
        conflicting = [status_payload([(0, "available")]), status_payload([(0, "charging")])]
        self.assertEqual(list(status_samples(conflicting, matches, OBSERVED)), [(OBSERVED, [])])

    def test_ambiguous_ids_and_test_data_are_rejected(self):
        self.assertFalse(static_matches(static_payload([EVSES[0], EVSES[0]]), REGISTER))
        sample = status_payload([(0, "available")])
        sample["messageContainer"]["payload"][0][STATUS]["headerInformation"] = {"informationStatus": {"value": "test"}}
        with self.assertRaises(ValueError):
            list(status_samples([sample], static_matches(static_payload(), REGISTER), OBSERVED))
