import json
import threading
import unittest
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import urlopen

from escrow_admin.api import Api, make_handler

from fixtures_builder import FEEDS


class ApiRouting(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.api = Api(FEEDS)

    def get(self, path, **params):
        return self.api.handle(path, {key: [value] for key, value in params.items()})

    def test_health(self):
        status, payload = self.get("/health")
        self.assertEqual(status, 200)
        self.assertEqual(payload["now"], 55)

    def test_partition_and_time_travel(self):
        status, payload = self.get("/partitions/north", at="38")
        self.assertEqual(status, 200)
        self.assertEqual(payload["group"], "gr-n1")
        self.assertEqual(payload["missing"], ["SWITCH_RESULT_UNKNOWN"])
        status, payload = self.get("/partitions/north")
        self.assertEqual(payload["group"], "gr-n2")

    def test_request_and_credentials(self):
        status, payload = self.get("/requests/fs-2")
        self.assertEqual(status, 200)
        self.assertEqual(payload["code"], "HELD_ACROSS_SWITCH")
        status, payload = self.get("/credentials")
        self.assertEqual(payload["usable"], ["cred-33"])
        self.assertEqual(payload["quarantined"], ["cred-11"])

    def test_readiness_and_destruction(self):
        status, payload = self.get("/partitions/north/readiness", target="gr-n2")
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        status, payload = self.get("/destruction/de-n", at="50")
        self.assertEqual(payload["details"]["vault_outcome"], "UNKNOWN")

    def test_unknown_route_and_bad_parameter(self):
        status, _ = self.get("/nope")
        self.assertEqual(status, 404)
        status, payload = self.get("/partitions/north", at="abc")
        self.assertEqual(status, 400)
        self.assertIn("integer", payload["error"])

    def test_unknown_identifier_is_bad_request(self):
        status, payload = self.get("/partitions/nowhere")
        self.assertEqual(status, 400)

    def test_http_round_trip(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(FEEDS))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            host, port = server.server_address
            with urlopen(f"http://{host}:{port}/requests/fs-1", timeout=5) as response:
                payload = json.load(response)
            self.assertEqual(payload["code"], "QUORUM_SHORT_AT_SIGNING")
            with self.assertRaises(HTTPError) as caught:
                urlopen(f"http://{host}:{port}/partitions/nowhere", timeout=5)
            self.assertEqual(caught.exception.code, 400)
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
