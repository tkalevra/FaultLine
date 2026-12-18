#!/usr/bin/env python3
"""MCP proxy with SSE framing shim for rmcp compatibility.

Listens on port 8082, forwards MCP requests to Cortex at 192.168.40.10:8002/mcp.
When client sends Accept: text/event-stream (as rmcp does), re-emits the JSON
response as a proper SSE event with event: message and data: lines.
"""
import http.server
import json
import urllib.request
import urllib.error


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        """SSE stream: client opens a GET to establish the event stream (rmcp)."""
        upstream = urllib.request.Request(
            "http://192.168.40.10:8002/mcp",
            headers={
                "Accept": "text/event-stream",
                "Cache-Control": "no-cache",
                "Authorization": "Bearer flk_4b6caf5d_RsWbUwNwjXaSFPemsQ2BEq1PuaG2u34SB2lG2C7cWLo",
                "X-OpenWebUI-User-Id": "34410f43-dd87-4263-b95e-871ec5afa646",
            },
            method="GET",
        )
        try:
            with urllib.request.urlopen(upstream, timeout=120) as resp:
                self.send_response(resp.status)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "keep-alive")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    self.wfile.flush()
        except urllib.error.HTTPError as e:
            error_body = e.read()
            self.send_response(e.code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(error_body)))
            self.end_headers()
            self.wfile.write(error_body)
        except Exception as e:
            self.send_response(502)
            self.end_headers()
            self.wfile.write(str(e).encode("utf-8"))

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(n)

        req = urllib.request.Request(
            "http://192.168.40.10:8002/mcp",
            data=body,
            headers={
                "Content-Type": "application/json",
                "Authorization": "Bearer flk_4b6caf5d_RsWbUwNwjXaSFPemsQ2BEq1PuaG2u34SB2lG2C7cWLo",
                "X-OpenWebUI-User-Id": "34410f43-dd87-4263-b95e-871ec5afa646",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                resp_body = resp.read()
                self.send_response(resp.status)

                # SSE shim: rmcp client sends Accept: text/event-stream and
                # expects the response framed as SSE with event: message line.
                accept = self.headers.get("Accept", "")
                if "text/event-stream" in accept:
                    self.send_header("Content-Type", "text/event-stream")
                    sse_body = b"event: message\ndata: " + resp_body + b"\n\n"
                    self.send_header("Content-Length", str(len(sse_body)))
                    self.end_headers()
                    self.wfile.write(sse_body)
                else:
                    content_type = resp.headers.get("Content-Type", "application/json")
                    self.send_header("Content-Type", content_type)
                    self.send_header("Content-Length", str(len(resp_body)))
                    self.end_headers()
                    self.wfile.write(resp_body)
        except urllib.error.HTTPError as e:
            error_body = e.read()
            self.send_response(e.code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(error_body)))
            self.end_headers()
            self.wfile.write(error_body)
        except Exception as e:
            self.send_response(502)
            self.end_headers()
            self.wfile.write(str(e).encode("utf-8"))

    def log_message(self, *a):
        pass


class ReusableHTTPServer(http.server.HTTPServer):
    allow_reuse_address = True


if __name__ == "__main__":
    s = ReusableHTTPServer(("0.0.0.0", 8082), Handler)
    print("MCP proxy with SSE shim on port 8082 -> 192.168.40.10:8002/mcp")
    s.serve_forever()
