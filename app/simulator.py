import http.client
import json
import socket
import struct
import subprocess
import sys
import time
from io import BytesIO
from urllib.error import HTTPError
from urllib.parse import urlsplit


class InterfaceHTTPConnection(http.client.HTTPConnection):
    def __init__(self, host, port, timeout, interface_index):
        super().__init__(host, port, timeout=timeout)
        self.interface_index = interface_index

    def connect(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.settimeout(self.timeout)
            # Windows uses a network-order DWORD for IP_UNICAST_IF.
            option = getattr(socket, "IP_UNICAST_IF", 31)
            sock.setsockopt(socket.IPPROTO_IP, option, struct.pack("!I", self.interface_index))
            sock.connect((self.host, self.port))
        except OSError:
            sock.close()
            raise
        self.sock = sock


def request_json_on_interface(url, method, body, headers, timeout, interface_index):
    if sys.platform != "win32":
        raise ValueError("The interface option requires Windows.")
    origin = urlsplit(url)
    path = origin.path or "/"
    if origin.query:
        path += "?" + origin.query
    connection = InterfaceHTTPConnection(origin.hostname, origin.port, timeout, interface_index)
    try:
        connection.request(method, path, body=body, headers=headers)
        with connection.getresponse() as response:
            if not 200 <= response.status < 300:
                raise HTTPError(url, response.status, response.reason, response.headers,
                                BytesIO(response.read(4096)))
            return json.load(response)
    finally:
        connection.close()


def windows_default_interfaces():
    if sys.platform != "win32":
        return []
    script = """
$connected = Get-NetIPInterface -AddressFamily IPv4 -ConnectionState Connected
Get-NetRoute -AddressFamily IPv4 -DestinationPrefix '0.0.0.0/0' -ErrorAction SilentlyContinue |
    ForEach-Object {
        $route = $_
        $interface = $connected | Where-Object InterfaceIndex -eq $route.InterfaceIndex | Select-Object -First 1
        if ($interface) {
            [pscustomobject]@{Index=$route.InterfaceIndex; Metric=($route.RouteMetric + $interface.InterfaceMetric)}
        }
    } | Sort-Object Metric,Index | Select-Object -ExpandProperty Index -Unique
"""
    try:
        routes = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
            creationflags=subprocess.CREATE_NO_WINDOW, capture_output=True,
            encoding="ascii", errors="replace", timeout=5, check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    return [int(line) for line in routes.stdout.splitlines() if line.strip().isdecimal()]


def create_simulator_client(client_type, key, interface_index=None, *, timeout=12, status_attempts=3):
    if interface_index is None:
        return client_type(key)

    class RoutedClient(client_type):
        def get_status(self):
            for attempt in range(status_attempts):
                try:
                    return super().get_status()
                except OSError as exc:
                    if attempt + 1 == status_attempts or (isinstance(exc, HTTPError) and exc.code < 500):
                        raise
                time.sleep(0.5 * (attempt + 1))

        def _request(self, method, path, payload=None):
            body = None
            if payload is not None:
                body = json.dumps(payload, allow_nan=False).encode("utf-8")
            headers = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}
            return request_json_on_interface(
                self.base_url + path, method, body, headers, self.timeout, interface_index
            )

    return RoutedClient(key, timeout=timeout)
