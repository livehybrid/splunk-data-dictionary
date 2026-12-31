"""ping.py and discovery_indexes.py: read-only endpoints."""


def test_ping(load, run, splunkd):
    h = load("ping").PingHandler
    assert run(h, "GET", "/data_dictionary/ping", session="sk-reader") == (200, {"ok": True, "app": "data_dictionary_for_splunk"})
    assert run(h, "GET", "/data_dictionary/ping", session=None, system=None)[0] == 401


def test_discovery_indexes_shape(load, run, splunkd):
    splunkd.indexes = [("main", {"totalEventCount": 5, "currentDBSizeMB": 1, "homePath": "/x"}), ("empty", {})]
    status, body = run(load("discovery_indexes").DiscoveryIndexesHandler, "GET", "/data_dictionary/discovery/indexes",
                       session="sk-reader")
    assert status == 200
    assert body == {"indexes": [{"name": "main", "totalEventCount": 5, "currentDBSizeMB": 1},
                                {"name": "empty", "totalEventCount": None, "currentDBSizeMB": None}]}
