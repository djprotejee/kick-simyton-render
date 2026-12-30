"""Open the official KICK player when simyton is live."""

import json
import logging
import os
from pathlib import Path
import shutil
import signal
import subprocess
import threading
import time
from http.client import HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen


CHANNEL = "simyton"
TOKEN_URL = "https://id.kick.com/oauth/token"
CHANNELS_URL = "https://api.kick.com/public/v1/channels"
POLL_SECONDS = 60
REQUEST_TIMEOUT = 15
PLAYER_PORT = 8765
PLAYER_PAGE = Path(__file__).with_name("player.html").read_bytes()


def request_json(request):
    with urlopen(request, timeout=REQUEST_TIMEOUT) as response:
        payload = json.load(response)
    if not isinstance(payload, dict):
        raise ValueError("Очікувалася JSON-відповідь KICK.")
    return payload


def describe_http_error(error):
    endpoint = urlsplit(error.geturl() or "").path
    operation = {
        "/oauth/token": "OAuth /oauth/token",
        "/public/v1/channels": "Channels /public/v1/channels",
    }.get(endpoint, "невідомий маршрут")

    if error.headers.get("cf-mitigated", "").strip().lower() == "challenge":
        return f"{operation}, Cloudflare challenge"

    media_type = error.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
    response_format = {
        "application/json": "JSON",
        "application/problem+json": "JSON",
        "text/html": "HTML",
    }.get(media_type, "інший формат відповіді")
    return f"{operation}, {response_format}"


class KickClient:
    def __init__(self, client_id, client_secret):
        self.client_id = client_id
        self.client_secret = client_secret
        self.access_token = None
        self.refresh_at = 0.0

    def token(self):
        if self.access_token and time.monotonic() < self.refresh_at:
            return self.access_token

        self.access_token = None
        body = urlencode(
            {
                "grant_type": "client_credentials",
                "client_id": self.client_id,
                "client_secret": self.client_secret,
            }
        ).encode("ascii")
        request = Request(
            TOKEN_URL,
            data=body,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        payload = request_json(request)
        access_token = payload.get("access_token")
        expires_in = payload.get("expires_in")
        if (
            not isinstance(access_token, str)
            or not access_token
            or type(expires_in) is not int
            or expires_in <= 0
        ):
            raise ValueError("KICK повернув неповні дані токена застосунку.")

        self.access_token = access_token
        self.refresh_at = time.monotonic() + max(0, expires_in - 30)
        return access_token

    def channel(self):
        query = urlencode({"slug": CHANNEL})
        request = Request(f"{CHANNELS_URL}?{query}", headers={"Accept": "application/json"})
        request.add_unredirected_header("Authorization", f"Bearer {self.token()}")
        return request_json(request)

    def stream_status(self):
        try:
            payload = self.channel()
        except HTTPError as error:
            if error.code != 401 or not self.access_token:
                raise
            self.access_token = None
            payload = self.channel()

        channels = payload.get("data")
        if not isinstance(channels, list) or len(channels) != 1:
            raise ValueError(f"KICK не повернув однозначну відповідь для {CHANNEL}.")

        channel = channels[0]
        if not isinstance(channel, dict) or channel.get("slug") != CHANNEL:
            raise ValueError(f"KICK повернув відповідь для іншого каналу замість {CHANNEL}.")

        stream = channel.get("stream")
        if not isinstance(stream, dict) or type(stream.get("is_live")) is not bool:
            raise ValueError("KICK не повернув підтверджений статус ефіру.")
        if not stream["is_live"]:
            return False, None

        started_at = stream.get("start_time")
        return True, started_at if isinstance(started_at, str) and started_at else None


class PlayerHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path != "/":
            self.send_error(404)
            return

        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(PLAYER_PAGE)))
        self.send_header("Cache-Control", "no-store")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; frame-src https://player.kick.com; "
            "style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'",
        )
        self.end_headers()
        self.wfile.write(PLAYER_PAGE)

    def log_message(self, format, *args):
        pass


class Browser:
    def __init__(self, firefox, profile, player_url):
        self.firefox = firefox
        self.profile = profile
        self.player_url = player_url
        self.process = None
        self.stream_start = None

        profile.mkdir(mode=0o700, parents=True, exist_ok=True)
        preferences = profile / "user.js"
        if not preferences.exists():
            preferences.write_text(
                'user_pref("browser.sessionstore.resume_from_crash", false);\n',
                encoding="utf-8",
            )

    def update(self, is_live, started_at):
        if not is_live:
            self.close()
            self.stream_start = None
            return

        if self.stream_start and started_at and self.stream_start != started_at:
            self.close()
        if started_at:
            self.stream_start = started_at

        if self.process is None or self.process.poll() is not None:
            env = os.environ.copy()
            env.pop("KICK_CLIENT_ID", None)
            env.pop("KICK_CLIENT_SECRET", None)
            logging.info("%s наживо. Відкриваю плеєр.", CHANNEL)
            self.process = subprocess.Popen(
                [self.firefox, "--profile", str(self.profile), "--new-window", self.player_url],
                env=env,
            )

    def close(self):
        process, self.process = self.process, None
        if process is None or process.poll() is not None:
            return

        logging.info("Закриваю вікно плеєра.")
        try:
            process.terminate()
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        except ProcessLookupError:
            process.wait()


def watch(client, browser, stopped):
    logging.info("Перевіряю статус %s кожні %s с.", CHANNEL, POLL_SECONDS)
    last_live = None
    while not stopped.is_set():
        delay = POLL_SECONDS
        try:
            is_live, started_at = client.stream_status()
            if not stopped.is_set():
                if not is_live and last_live is not False:
                    logging.info("%s офлайн.", CHANNEL)
                browser.update(is_live, started_at)
                last_live = is_live
        except HTTPError as error:
            retry_after = error.headers.get("Retry-After", "")
            if error.code in (429, 503) and retry_after.isdecimal():
                delay = max(delay, int(retry_after))
            logging.warning(
                "KICK API: HTTP %s (%s). Повтор через %s с.",
                error.code,
                describe_http_error(error),
                delay,
            )
        except (OSError, HTTPException, ValueError) as error:
            logging.warning("Не вдалося оновити стан. Повтор через %s с. %s", delay, error)
        stopped.wait(delay)


def main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    client_id = os.environ.get("KICK_CLIENT_ID", "").strip()
    client_secret = os.environ.get("KICK_CLIENT_SECRET", "").strip()
    if not client_id or not client_secret:
        raise SystemExit("Заповни KICK_CLIENT_ID і KICK_CLIENT_SECRET для служби.")
    firefox = shutil.which("firefox") or shutil.which("firefox-esr")
    if not firefox or not os.environ.get("DISPLAY"):
        raise SystemExit("Потрібні Firefox і графічний сеанс.")

    state_directory = Path(
        os.environ.get("STATE_DIRECTORY") or Path.home() / ".local/state/kick-simyton"
    )
    stopped = threading.Event()

    def request_stop(signum, frame):
        stopped.set()

    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)
    client = KickClient(client_id, client_secret)

    with ThreadingHTTPServer(("127.0.0.1", PLAYER_PORT), PlayerHandler) as server:
        player_url = f"http://127.0.0.1:{server.server_port}/"
        browser = Browser(firefox, state_directory / "firefox", player_url)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            watch(client, browser, stopped)
        finally:
            browser.close()
            server.shutdown()


if __name__ == "__main__":
    main()
