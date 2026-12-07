"""PagerDuty stand-in for test-local.sh's real-curl cases, so curl's own
retries run. Binds 127.0.0.1 on a free port, writes the port to argv[1] and
logs each request path to argv[2].

  /services/PFLAKY1  429 twice, then 200
  /services/PLIMIT1  429 every time, with PagerDuty's rate-limit headers
"""
import json
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer

SEEN = {}
LIMITED = (429, {"error": {"message": "Rate Limit Exceeded", "code": 2020}},
           {"ratelimit-limit": "960", "ratelimit-remaining": "0", "ratelimit-reset": "40"})


def service(sid):
    return {"service": {"id": sid, "name": f"Service {sid}", "status": "active",
                        "escalation_policy": {"id": "PEP0001"}}}


ROUTES = {
    "/services/PFLAKY1": lambda n: LIMITED if n <= 2 else (200, service("PFLAKY1"), {}),
    "/services/PLIMIT1": lambda n: LIMITED,
    "/escalation_policies/PEP0001": lambda n: (200, {"escalation_policy": {
        "name": "Primary", "escalation_rules": [{"targets": [{"type": "schedule_reference", "id": "PSCH001"}]}]}}, {}),
    "/schedules/PSCH001": lambda n: (200, {"schedule": {"schedule_layers": [{
        "rotation_turn_length_seconds": 604800,
        "users": [{"user": {"id": "PUSER01"}}, {"user": {"id": "PUSER02"}}]}]}}, {}),
}


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        path = self.path.split("?")[0]
        SEEN[path] = SEEN.get(path, 0) + 1
        code, body, headers = ROUTES.get(path, lambda n: (404, {"error": {"code": 2100}}, {}))(SEEN[path])
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        for key, value in headers.items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(data)
        with open(sys.argv[2], "a") as log:
            log.write(path + "\n")

    def log_message(self, *args):
        pass


server = HTTPServer(("127.0.0.1", 0), Handler)
with open(sys.argv[1], "w") as f:
    f.write(str(server.server_address[1]))
server.serve_forever()
