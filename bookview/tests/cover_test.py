import getpass
import re
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx

API_URL = "https://api.tanshuapi.com/api/isbn_base/v1/index"
MAX_IMAGE_BYTES = 5 * 1024 * 1024
TANSHU_HOST = "static.tanshuapi.com"
SHOWAPI_HOST = "static1.showapi.com"


def normalize_isbn13(value):
    value = re.sub(r"[\s-]", "", value).upper()
    if len(value) == 13 and value.isdigit():
        check = (10 - sum(int(n) * (1 if i % 2 == 0 else 3)
                          for i, n in enumerate(value[:12])) % 10) % 10
        return value if check == int(value[-1]) else ""
    if len(value) == 10 and value[:9].isdigit() and (value[-1].isdigit() or value[-1] == "X"):
        checksum = sum((10 - i) * (10 if n == "X" else int(n))
                       for i, n in enumerate(value))
        if checksum % 11 == 0:
            base = "978" + value[:9]
            check = (10 - sum(int(n) * (1 if i % 2 == 0 else 3)
                              for i, n in enumerate(base)) % 10) % 10
            return base + str(check)
    return ""


def validate_image_url(url):
    parts = urlsplit(url.strip())
    try:
        port = parts.port
    except ValueError as exc:
        raise ValueError("URL 端口无效") from exc

    host = parts.hostname or ""
    if (parts.scheme.lower() not in {"http", "https"}
            or parts.username or parts.password or port not in (None, 80, 443)):
        raise ValueError("URL 格式不受支持")
    if host == TANSHU_HOST and parts.path.startswith("/isbn/"):
        pass
    elif host == SHOWAPI_HOST and parts.path.startswith("/app2/isbn/"):
        pass
    else:
        raise ValueError(f"图片地址不在允许列表：host={host}, path={parts.path}")
    return urlunsplit(("https", host, parts.path, parts.query, ""))


def image_suffix(content):
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if content.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if content.startswith((b"GIF87a", b"GIF89a")):
        return ".gif"
    if len(content) >= 12 and content[:4] == b"RIFF" and content[8:12] == b"WEBP":
        return ".webp"
    return ""


def main():
    isbn = normalize_isbn13(input("ISBN: "))
    if not isbn:
        raise SystemExit("ISBN 格式或校验位无效")
    api_key = getpass.getpass("探数 API key（输入不回显）: ").strip()
    if not api_key:
        raise SystemExit("API key 不能为空")

    timeout = httpx.Timeout(8.0, connect=3.0)
    with httpx.Client(timeout=timeout, follow_redirects=False, trust_env=False) as client:
        response = client.get(API_URL, params={"key": api_key, "isbn": isbn})
        print("API HTTP 状态:", response.status_code)
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict) or payload.get("code") != 1 or not isinstance(payload.get("data"), dict):
            raise SystemExit(f"API 查询未成功：code={payload.get('code') if isinstance(payload, dict) else 'invalid'}, msg={payload.get('msg', '') if isinstance(payload, dict) else ''}")

        data = payload["data"]
        returned_isbn = data.get("isbn")
        if isinstance(returned_isbn, str) and returned_isbn.strip():
            if normalize_isbn13(returned_isbn) != isbn:
                raise SystemExit("API 返回的 ISBN 与查询值不一致")
        image_url = data.get("img")
        if not isinstance(image_url, str) or not image_url.strip():
            raise SystemExit("API 没有返回图片地址")

        first_url = validate_image_url(image_url)
        parsed = urlsplit(first_url)
        print("API 查询成功；图片主机/路径:", parsed.hostname + parsed.path)
        headers = {"User-Agent": "Bookview/1.0 cover downloader"}
        if parsed.hostname == TANSHU_HOST:
            headers["Referer"] = "https://www.tanshuapi.com/"

        with httpx.Client(timeout=timeout, follow_redirects=False, trust_env=False, headers=headers) as downloader:
            current_url = first_url
            for redirect_count in range(4):
                with downloader.stream("GET", current_url) as image_response:
                    if image_response.status_code in (301, 302, 303, 307, 308):
                        location = image_response.headers.get("location")
                        if not location or redirect_count == 3:
                            raise SystemExit("图片重定向缺少地址或次数过多")
                        current_url = validate_image_url(urljoin(current_url, location))
                        continue
                    image_response.raise_for_status()
                    content_type = image_response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
                    chunks = bytearray()
                    for chunk in image_response.iter_bytes():
                        chunks.extend(chunk)
                        if len(chunks) > MAX_IMAGE_BYTES:
                            raise SystemExit("图片超过 5 MiB")

                suffix = image_suffix(bytes(chunks))
                expected_type = {".png": "image/png", ".jpg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp"}.get(suffix)
                if not suffix or content_type != expected_type:
                    raise SystemExit(f"图片格式/MIME 不匹配：format={suffix or 'unknown'}, MIME={content_type or 'missing'}")
                print(f"下载验证成功：HTTP {image_response.status_code}, {content_type}, {len(chunks)} bytes, {suffix}")
                return
            raise SystemExit("图片重定向次数过多")


if __name__ == "__main__":
    try:
        main()
    except httpx.HTTPError as exc:
        raise SystemExit(f"HTTP 请求失败：{type(exc).__name__}: {exc}") from exc