import http.client
import ssl

context = ssl.create_default_context(cafile="/fixture/tls.crt")
connection = http.client.HTTPSConnection(
    "public.test", 9443, timeout=5, context=context
)
connection.request("GET", "/")
response = connection.getresponse()
assert response.status == 503
assert response.headers.get_content_type() == "text/html"
assert response.headers["Cache-Control"] == "no-store"
assert b'data-public-entry-mode="maintenance"' in response.read(4096)
connection.close()
