"""Probe the origin without exposing the synthetic client key or headers."""

from http.client import HTTPSConnection
import socket
import ssl
import sys


class TLSConnection(HTTPSConnection):
    def __init__(self, address, port, *, name, context, timeout=5):
        super().__init__(address, port, timeout=timeout, context=context)
        self.name = name

    def connect(self):
        raw = socket.create_connection((self.host, self.port), self.timeout)
        try:
            self.sock = self._context.wrap_socket(
                raw, server_hostname=self.name
            )
        except OSError:
            raw.close()
            raise


def check_origin(address, port, name, authority, expected, client):
    context = ssl.create_default_context(cafile="/origin-ca.crt")
    if client == "client":
        context.load_cert_chain("/client.crt", "/client.key")
    connection = TLSConnection(address, int(port), name=name, context=context)
    try:
        connection.request(
            "GET",
            "/healthz",
            headers={"Host": authority, "X-Real-IP": "203.0.113.14"},
        )
        with connection.getresponse() as response:
            if expected == "tls-denied":
                assert response.status == 400, response.status
            else:
                assert response.status == int(expected), response.status
                response.read()
    except ssl.SSLError as error:
        assert expected == "tls-denied", error
    finally:
        connection.close()


if __name__ == "__main__":
    check_origin(*sys.argv[1:])
