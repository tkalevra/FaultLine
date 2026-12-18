#!/usr/bin/env python3
"""Simple HTTP proxy: codex openai_responses -> llama.cpp chat/completions (with SSE translation)
Also serves as MCP pass-through on port 8082.
"""
import http.server
import json
import urllib.request
import urllib.error


def extract_text(content):
    """Extract plain text from content which may be a string or array of content items."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict):
                if item.get("type") == "text":
                    parts.append(item.get("text", ""))
                elif item.get("type") == "additional_tools":
                    continue
                elif item.get("type") == "image_url":
                    parts.append(f"[image: {item.get('image_url', {}).get('url', '')}]")
                elif item.get("type") == "tool_use":
                    parts.append(f"[tool_use: {item.get('name', '')}]")
                elif item.get("type") == "tool_result":
                    parts.append(f"[tool_result: {item.get('content', '')}]")
            elif isinstance(item, str):
                parts.append(item)
        return " ".join(p for p in parts if p)
    return str(content) if content else ""


def responses_to_chat(data):
    """Convert openai_responses format to openai_chat_completions format."""
    input_data = data.get("input", [])
    messages = []
    tools = []

    for item in input_data:
        if not isinstance(item, dict):
            continue
        role = item.get("role", "user")
        content = item.get("content", "")
        item_type = item.get("type", "")

        if item_type == "function_call":
            messages.append({
                "role": "assistant",
                "content": None,
                "tool_calls": [{
                    "id": item.get("call_id", ""),
                    "type": "function",
                    "function": {
                        "name": item.get("name", ""),
                        "arguments": item.get("arguments", "{}")
                    }
                }]
            })
        elif item_type == "function_call_output":
            messages.append({
                "role": "tool",
                "content": extract_text(content),
                "tool_call_id": item.get("call_id", "")
            })
        elif item_type == "additional_tools":
            continue
        elif role in ("user", "assistant"):
            messages.append({"role": role, "content": extract_text(content)})

    if "tools" in data:
        tools = data["tools"]

    return {
        "model": data.get("model", "Qwen3.6-35B-A3B-Q4_K_M"),
        "messages": messages,
        "tools": tools if tools else None,
        "temperature": data.get("temperature", 0.7),
        "max_tokens": data.get("max_tokens", 1024),
        "stream": False,
    }


class SimpleProxyHandler(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        if self.path == "/v1/responses":
            n = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(n)
            try:
                data = json.loads(body)
            except Exception:
                self.send_response(400)
                self.end_headers()
                return

            input_data = data.get("input", [])
            messages = []
            tools = []

            for item in input_data:
                if not isinstance(item, dict):
                    continue
                role = item.get("role", "user")
                content = item.get("content", "")
                item_type = item.get("type", "")

                if item_type == "function_call":
                    messages.append({
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [{
                            "id": item.get("call_id", ""),
                            "type": "function",
                            "function": {
                                "name": item.get("name", ""),
                                "arguments": item.get("arguments", "{}")
                            }
                        }]
                    })
                elif item_type == "function_call_output":
                    messages.append({
                        "role": "tool",
                        "content": extract_text(content),
                        "tool_call_id": item.get("call_id", "")
                    })
                elif item_type == "additional_tools":
                    continue
                elif role in ("user", "assistant"):
                    messages.append({"role": role, "content": extract_text(content)})

            if "tools" in data:
                tools = data["tools"]

            upstream_body = json.dumps(responses_to_chat(data)).encode("utf-8")

            upstream = urllib.request.Request(
                "http://192.168.40.20:8080/v1/chat/completions",
                data=upstream_body,
                headers={
                    "Content-Type": "application/json",
                    "Authorization": "Bearer swD3Zmt5rGJhel1fYHTB0nCjvAkySVEq7iozbQI4RULXp69N",
                },
                method="POST",
            )
            try:
                with urllib.request.urlopen(upstream, timeout=120) as resp:
                    resp_body = resp.read()
                    self.send_response(resp.status)
                    self.send_header("Content-Type", resp.headers.get("Content-Type", "application/json"))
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
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, *a):
        pass


class MCPHandler(http.server.BaseHTTPRequestHandler):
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
                self.send_header("Content-Type", resp.headers.get("Content-Type", "text/event-stream"))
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


def run_simple_proxy():
    s = ReusableHTTPServer(("0.0.0.0", 8081), SimpleProxyHandler)
    print("Simple proxy on port 8081")
    s.serve_forever()


def run_mcp_proxy():
    s = ReusableHTTPServer(("0.0.0.0", 8082), MCPHandler)
    print("MCP proxy on port 8082")
    s.serve_forever()


if __name__ == "__main__":
    import threading

    mcp_thread = threading.Thread(target=run_mcp_proxy, daemon=True)
    mcp_thread.start()
    print("MCP proxy on port 8082")

    s = ReusableHTTPServer(("0.0.0.0", 8081), SimpleProxyHandler)
    print("Simple proxy on port 8081")
    s.serve_forever()