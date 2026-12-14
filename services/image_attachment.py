"""Bounded public-image downloads for Discord attachments."""
import ipaddress
from urllib.parse import urlsplit

import aiohttp

MAX_BYTES = 8 * 1024 * 1024


def public_url(url):
    parsed = urlsplit(url)
    if parsed.scheme not in {"https", "http"} or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("Not a public image URL")
    if parsed.port not in {None, 80, 443}:
        raise ValueError("Unsupported image port")
    try:
        address = ipaddress.ip_address(parsed.hostname)
    except ValueError:
        return
    if not address.is_global:
        raise ValueError("Private image address")


class PublicResolver(aiohttp.resolver.ThreadedResolver):
    async def resolve(self, host, port=0, family=0):
        records = await super().resolve(host, port, family)
        if not records or any(not ipaddress.ip_address(item["host"]).is_global for item in records):
            raise OSError("Image host is not public")
        return records


def image_extension(data):
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    raise ValueError("The source did not return a supported image")


async def download_image(url):
    # Resolver checks apply to every redirect and pin the checked DNS answers.
    public_url(url)
    connector = aiohttp.TCPConnector(resolver=PublicResolver())
    async with aiohttp.ClientSession(connector=connector, timeout=aiohttp.ClientTimeout(total=20)) as session:
        for _ in range(4):
            public_url(url)
            async with session.get(url, allow_redirects=False) as response:
                if response.status in {301, 302, 303, 307, 308}:
                    from urllib.parse import urljoin
                    url = urljoin(url, response.headers.get("Location", ""))
                    continue
                response.raise_for_status()
                if response.content_length and response.content_length > MAX_BYTES:
                    raise ValueError("Image is too large to attach")
                data = bytearray()
                async for chunk in response.content.iter_chunked(65536):
                    data.extend(chunk)
                    if len(data) > MAX_BYTES:
                        raise ValueError("Image is too large to attach")
                return bytes(data), image_extension(data)
    raise ValueError("Too many image redirects")
