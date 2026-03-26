# Copyright © 2026

from __future__ import annotations

import argparse
import html
import json
import re
import shlex
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional
from urllib.error import HTTPError
from urllib.parse import parse_qs, quote_plus, unquote, urlparse
from urllib.request import Request, urlopen


DEFAULT_MODEL = "mlx-community/GLM-4.7-Flash-8bit"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8080
DEFAULT_SYSTEM_PROMPT = (
    "You are a helpful terminal assistant with access to web tools. "
    "When web tools are enabled, you must use them on every user turn before answering. "
    "Call search_web first, then call open_url on at least one relevant result, and only then "
    "answer using the fetched evidence. Do not answer from memory alone when web tools are enabled. "
    "Cite URLs when useful."
)
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/123.0.0.0 Safari/537.36"
)


def json_request(
    method: str,
    url: str,
    *,
    payload: Optional[dict[str, Any]] = None,
    timeout: int = 60,
) -> Any:
    data = None
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "application/json",
    }
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"

    request = Request(url, data=data, headers=headers, method=method)
    try:
        with urlopen(request, timeout=timeout) as response:
            body = response.read().decode("utf-8", errors="replace")
    except HTTPError as exc:
        error_body = exc.read().decode("utf-8", errors="replace")
        detail = clean_http_error_body(error_body)
        raise RuntimeError(f"HTTP {exc.code} from {url}: {detail}") from exc
    return json.loads(body)


def clean_http_error_body(error_body: str, *, max_chars: int = 1600) -> str:
    text = error_body.strip()
    if not text:
        return "No response body."

    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        detail = text
    else:
        if isinstance(payload, dict):
            detail = payload.get("error") or payload.get("message") or json.dumps(
                payload,
                ensure_ascii=False,
            )
        else:
            detail = json.dumps(payload, ensure_ascii=False)

    detail = clean_text_block(detail)
    if len(detail) > max_chars:
        detail = detail[:max_chars].rsplit(" ", 1)[0].rstrip() + " ..."
    return detail


def http_text(url: str, *, timeout: int = 30, referer: Optional[str] = None) -> tuple[str, str]:
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,text/plain;q=0.8,*/*;q=0.7",
    }
    if referer:
        headers["Referer"] = referer
    request = Request(url, headers=headers)
    with urlopen(request, timeout=timeout) as response:
        content_type = response.headers.get("Content-Type", "")
        charset = response.headers.get_content_charset() or "utf-8"
        body = response.read().decode(charset, errors="replace")
    return body, content_type


def server_health(base_url: str, *, timeout: int = 5) -> bool:
    try:
        payload = json_request("GET", f"{base_url}/health", timeout=timeout)
    except Exception:
        return False
    return isinstance(payload, dict) and payload.get("status") == "ok"


def clean_text_block(text: str) -> str:
    text = html.unescape(text).replace("\xa0", " ")
    text = text.replace("\r", "")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r" *\n *", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def strip_tags(fragment: str) -> str:
    text = re.sub(r"(?is)<script.*?>.*?</script>", " ", fragment)
    text = re.sub(r"(?is)<style.*?>.*?</style>", " ", text)
    text = re.sub(r"(?is)<noscript.*?>.*?</noscript>", " ", text)
    text = re.sub(r"(?is)<!--.*?-->", " ", text)
    text = re.sub(r"(?i)<br\s*/?>", "\n", text)
    text = re.sub(
        r"(?i)</(p|div|section|article|li|ul|ol|h1|h2|h3|h4|pre|blockquote)>",
        "\n",
        text,
    )
    text = re.sub(r"<[^>]+>", " ", text)
    return clean_text_block(text)


def decode_search_redirect(href: str) -> str:
    href = href.strip()
    if href.startswith("//"):
        href = f"https:{href}"
    parsed = urlparse(href)
    params = parse_qs(parsed.query)
    if "uddg" in params and params["uddg"]:
        return unquote(params["uddg"][0])
    return href


def extract_meta_description(html_text: str) -> str:
    patterns = (
        r'(?is)<meta[^>]+name=["\']description["\'][^>]+content=["\'](.*?)["\']',
        r'(?is)<meta[^>]+property=["\']og:description["\'][^>]+content=["\'](.*?)["\']',
    )
    for pattern in patterns:
        match = re.search(pattern, html_text)
        if match:
            return clean_text_block(match.group(1))
    return ""


def extract_datetimes(html_text: str) -> list[str]:
    values = re.findall(
        r'(?is)<(?:relative-time|time)[^>]+datetime=["\'](.*?)["\']',
        html_text,
    )
    seen: set[str] = set()
    datetimes: list[str] = []
    for value in values:
        cleaned = clean_text_block(value)
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            datetimes.append(cleaned)
    return datetimes[:10]


def extract_version_like_strings(html_text: str) -> list[str]:
    values = re.findall(r"\bv\d+\.\d+(?:\.\d+)?\b", html_text)
    seen: set[str] = set()
    versions: list[str] = []
    for value in values:
        if value not in seen:
            seen.add(value)
            versions.append(value)
    return versions[:20]


def extract_headings(html_text: str) -> list[str]:
    headings = [
        strip_tags(fragment)
        for fragment in re.findall(r"(?is)<h[1-3][^>]*>(.*?)</h[1-3]>", html_text)
    ]
    deduped: list[str] = []
    seen: set[str] = set()
    for heading in headings:
        if heading and heading not in seen:
            seen.add(heading)
            deduped.append(heading)
    return deduped[:20]


def extract_page_text(html_text: str, *, max_chars: int) -> dict[str, Any]:
    title_match = re.search(r"(?is)<title>(.*?)</title>", html_text)
    title = clean_text_block(title_match.group(1)) if title_match else ""
    description = extract_meta_description(html_text)
    datetimes = extract_datetimes(html_text)
    version_strings = extract_version_like_strings(html_text)
    headings = extract_headings(html_text)

    paragraph_matches = re.findall(
        r"(?is)<(p|li|blockquote|pre|h1|h2|h3)[^>]*>(.*?)</\1>",
        html_text,
    )
    blocks: list[str] = []
    seen: set[str] = set()
    for _, fragment in paragraph_matches:
        block = strip_tags(fragment)
        if not block or block in seen:
            continue
        seen.add(block)
        blocks.append(block)

    if not blocks:
        body_match = re.search(r"(?is)<body[^>]*>(.*?)</body>", html_text)
        if body_match:
            blocks = [strip_tags(body_match.group(1))]

    text = "\n\n".join(blocks).strip()
    if len(text) > max_chars:
        text = text[:max_chars].rsplit(" ", 1)[0].rstrip() + " ..."

    return {
        "title": title,
        "description": description,
        "datetimes": datetimes,
        "version_strings": version_strings,
        "headings": headings,
        "text": text,
    }


def search_duckduckgo(
    query: str,
    *,
    max_results: int = 5,
    domain: Optional[str] = None,
    timeout: int = 20,
) -> dict[str, Any]:
    search_query = query.strip()
    if domain:
        search_query = f"site:{domain} {search_query}"

    url = f"https://html.duckduckgo.com/html/?q={quote_plus(search_query)}"
    html_text, _ = http_text(url, timeout=timeout, referer="https://duckduckgo.com/")

    blocks = re.split(r'(?is)<div class="result results_links[^"]*?">', html_text)[1:]
    results: list[dict[str, str]] = []

    for block in blocks:
        title_match = re.search(
            r'(?is)<a[^>]+class="result__a"[^>]+href="(.*?)"[^>]*>(.*?)</a>',
            block,
        )
        if not title_match:
            continue

        snippet_match = re.search(
            r'(?is)<a[^>]+class="result__snippet"[^>]*>(.*?)</a>',
            block,
        )

        href = decode_search_redirect(html.unescape(title_match.group(1)))
        title = strip_tags(title_match.group(2))
        snippet = strip_tags(snippet_match.group(1)) if snippet_match else ""

        if domain:
            parsed = urlparse(href)
            if domain not in parsed.netloc:
                continue

        results.append(
            {
                "title": title,
                "url": href,
                "snippet": snippet,
            }
        )
        if len(results) >= max_results:
            break

    return {
        "query": query,
        "domain": domain,
        "results": results,
    }


def open_web_page(url: str, *, max_chars: int = 8000, timeout: int = 20) -> dict[str, Any]:
    html_text, content_type = http_text(url, timeout=timeout)
    payload: dict[str, Any] = {
        "url": url,
        "content_type": content_type,
    }

    if "html" in content_type.lower():
        payload.update(extract_page_text(html_text, max_chars=max_chars))
    else:
        text = clean_text_block(html_text)
        if len(text) > max_chars:
            text = text[:max_chars].rsplit(" ", 1)[0].rstrip() + " ..."
        payload.update(
            {
                "title": "",
                "description": "",
                "datetimes": [],
                "version_strings": [],
                "headings": [],
                "text": text,
            }
        )

    return payload


def tool_schemas() -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "function": {
                "name": "search_web",
                "description": "Search the public web for up-to-date information and return top results with snippets.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": "Search query."},
                        "max_results": {
                            "type": "integer",
                            "description": "Maximum number of results to return.",
                            "default": 5,
                        },
                        "domain": {
                            "type": "string",
                            "description": "Optional domain filter, for example github.com or reuters.com.",
                        },
                    },
                    "required": ["query"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "open_url",
                "description": "Fetch a web page and return cleaned visible text plus any extracted datetime values.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "url": {"type": "string", "description": "The URL to open."},
                        "max_chars": {
                            "type": "integer",
                            "description": "Maximum number of visible characters to return.",
                            "default": 8000,
                        },
                    },
                    "required": ["url"],
                },
            },
        },
    ]


@dataclass
class ChatTurn:
    text: str
    reasoning: str
    response: dict[str, Any]
    tool_rounds: int


class ServerManager:
    def __init__(
        self,
        *,
        model: str,
        host: str,
        port: int,
        log_file: Path,
        start_timeout: int,
        extra_args: list[str],
    ):
        self.model = model
        self.host = host
        self.port = port
        self.log_file = log_file
        self.start_timeout = start_timeout
        self.extra_args = extra_args
        self.process: Optional[subprocess.Popen[str]] = None

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def ensure_running(self) -> None:
        if server_health(self.base_url):
            return

        self.log_file.parent.mkdir(parents=True, exist_ok=True)
        handle = self.log_file.open("a", encoding="utf-8")
        command = [
            sys.executable,
            "-m",
            "mlx_lm",
            "server",
            "--model",
            self.model,
            "--host",
            self.host,
            "--port",
            str(self.port),
            *self.extra_args,
        ]
        self.process = subprocess.Popen(
            command,
            stdout=handle,
            stderr=subprocess.STDOUT,
            text=True,
        )

        deadline = time.time() + self.start_timeout
        while time.time() < deadline:
            if self.process.poll() is not None:
                raise RuntimeError(
                    f"mlx_lm.server exited early. Check {self.log_file} for details."
                )
            if server_health(self.base_url):
                return
            time.sleep(1)

        raise RuntimeError(
            f"Timed out waiting for mlx_lm.server on {self.base_url}. "
            f"Check {self.log_file} for details."
        )

    def stop(self) -> None:
        if self.process is None or self.process.poll() is not None:
            return
        self.process.terminate()
        try:
            self.process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.process.kill()


class MLXWebChat:
    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        system_prompt: str,
        max_tokens: int,
        temperature: float,
        top_p: float,
        max_tool_rounds: int,
        chat_template_kwargs: Optional[dict[str, Any]],
        web_enabled: bool,
        always_web: bool,
        always_web_results: int,
        always_web_open_results: int,
        always_web_max_chars: int,
        verbose_tools: bool,
    ):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.system_prompt = system_prompt
        self.max_tokens = max_tokens
        self.temperature = temperature
        self.top_p = top_p
        self.max_tool_rounds = max_tool_rounds
        self.chat_template_kwargs = chat_template_kwargs
        self.web_enabled = web_enabled
        self.always_web = always_web
        self.always_web_results = always_web_results
        self.always_web_open_results = always_web_open_results
        self.always_web_max_chars = always_web_max_chars
        self.verbose_tools = verbose_tools
        self.messages: list[dict[str, Any]] = []
        self.reset()

    def reset(self) -> None:
        self.messages = []
        if self.system_prompt:
            self.messages.append({"role": "system", "content": self.system_prompt})

    def build_request_messages(
        self,
        *,
        turn_user_index: int,
        enforce_tool_use: bool,
        retry_after_missed_tool_call: bool,
    ) -> list[dict[str, Any]]:
        request_messages: list[dict[str, Any]] = []
        for index, message in enumerate(self.messages):
            if (
                index == turn_user_index
                and message.get("role") == "user"
                and enforce_tool_use
            ):
                augmented = dict(message)
                prefix = (
                    "Web tools are enabled for this turn. Before answering, you must call "
                    "search_web at least once and then call open_url on at least one relevant "
                    "result. Use the fetched evidence in your answer and do not answer from "
                    "memory alone.\n\n"
                )
                if retry_after_missed_tool_call:
                    prefix = (
                        "You previously answered without using the required web tools. "
                        "Stop, use search_web first, then open_url on at least one relevant "
                        "result, and only then answer.\n\n"
                    )
                augmented["content"] = prefix + str(message.get("content", ""))
                request_messages.append(augmented)
            else:
                request_messages.append(message)
        return request_messages

    def run_turn(self, user_text: str) -> ChatTurn:
        self.messages.append({"role": "user", "content": user_text})
        turn_user_index = len(self.messages) - 1
        reasoning_parts: list[str] = []
        missed_required_tool_call = False

        for round_index in range(self.max_tool_rounds + 1):
            payload: dict[str, Any] = {
                "model": self.model,
                "messages": self.build_request_messages(
                    turn_user_index=turn_user_index,
                    enforce_tool_use=self.web_enabled,
                    retry_after_missed_tool_call=missed_required_tool_call,
                ),
                "max_tokens": self.max_tokens,
                "temperature": self.temperature,
                "top_p": self.top_p,
                "stream": False,
            }
            if self.chat_template_kwargs is not None:
                payload["chat_template_kwargs"] = self.chat_template_kwargs
            if self.web_enabled:
                payload["tools"] = tool_schemas()

            response = json_request(
                "POST",
                f"{self.base_url}/v1/chat/completions",
                payload=payload,
                timeout=600,
            )
            choice = response["choices"][0]
            message = choice.get("message", {})
            content = message.get("content") or ""
            reasoning = message.get("reasoning") or ""
            tool_calls = message.get("tool_calls") or []

            if reasoning:
                reasoning_parts.append(reasoning)

            if tool_calls:
                assistant_message: dict[str, Any] = {
                    "role": "assistant",
                    "content": content,
                    "tool_calls": tool_calls,
                }
                self.messages.append(assistant_message)
                for tool_call in tool_calls:
                    tool_result = self.execute_tool_call(tool_call)
                    self.messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tool_call.get("id"),
                            "content": json.dumps(tool_result, ensure_ascii=False),
                        }
                    )
                missed_required_tool_call = False
                continue

            if self.web_enabled and round_index == 0:
                missed_required_tool_call = True
                continue

            self.messages.append({"role": "assistant", "content": content})
            return ChatTurn(
                text=content,
                reasoning="\n\n".join(part for part in reasoning_parts if part),
                response=response,
                tool_rounds=round_index,
            )

        raise RuntimeError(
            f"Exceeded max tool rounds ({self.max_tool_rounds}). "
            "Try increasing --max-tool-rounds."
        )

    def execute_tool_call(self, tool_call: dict[str, Any]) -> dict[str, Any]:
        function = tool_call.get("function") or {}
        name = function.get("name", "")
        arguments = function.get("arguments", {})

        if isinstance(arguments, str):
            try:
                arguments = json.loads(arguments)
            except json.JSONDecodeError:
                arguments = {}

        if self.verbose_tools:
            print(f"\n[tool] {name} {json.dumps(arguments, ensure_ascii=False)}", file=sys.stderr)

        try:
            if name == "search_web":
                result = search_duckduckgo(
                    arguments["query"],
                    max_results=int(arguments.get("max_results", 5)),
                    domain=arguments.get("domain"),
                )
            elif name == "open_url":
                result = open_web_page(
                    arguments["url"],
                    max_chars=int(arguments.get("max_chars", 8000)),
                )
            else:
                result = {"ok": False, "error": f"Unknown tool: {name}"}
        except Exception as exc:  # noqa: BLE001
            result = {"ok": False, "error": str(exc)}

        if "ok" not in result:
            result["ok"] = True
        result["tool_name"] = name
        return result


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Terminal chat client for mlx_lm.server with web-search tools."
    )
    parser.add_argument("--model", default=DEFAULT_MODEL, help="Model repo ID or local path.")
    parser.add_argument("--host", default=DEFAULT_HOST, help="Server host.")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="Server port.")
    parser.add_argument(
        "--system-prompt",
        default=DEFAULT_SYSTEM_PROMPT,
        help="System prompt for the assistant.",
    )
    parser.add_argument(
        "--max-tokens",
        type=int,
        default=8192,
        help="Maximum tokens per assistant response.",
    )
    parser.add_argument(
        "--temperature",
        type=float,
        default=0.3,
        help="Sampling temperature.",
    )
    parser.add_argument("--top-p", type=float, default=0.97, help="Top-p sampling.")
    parser.add_argument(
        "--max-tool-rounds",
        type=int,
        default=2000,
        help="Maximum recursive tool-use rounds per user turn.",
    )
    parser.add_argument(
        "--chat-template-kwargs",
        default=None,
        help='JSON string passed to `chat_template_kwargs`, e.g. \'{"enable_thinking": false}\'.',
    )
    parser.add_argument(
        "--prompt",
        default=None,
        help="Optional one-shot prompt. If omitted, start interactive chat.",
    )
    parser.add_argument(
        "--no-web",
        action="store_true",
        help="Disable tools and use the client as a plain terminal chat.",
    )
    parser.add_argument(
        "--always-web",
        action="store_true",
        help="Deprecated no-op. Web tool use is now forced by default whenever web tools are enabled.",
    )
    parser.add_argument(
        "--always-web-results",
        type=int,
        default=60,
        help="Deprecated no-op kept for compatibility with older commands.",
    )
    parser.add_argument(
        "--always-web-open-results",
        type=int,
        default=25,
        help="Deprecated no-op kept for compatibility with older commands.",
    )
    parser.add_argument(
        "--always-web-max-chars",
        type=int,
        default=8763,
        help="Deprecated no-op kept for compatibility with older commands.",
    )
    parser.add_argument(
        "--no-auto-server",
        action="store_true",
        help="Do not auto-start mlx_lm.server if health check fails.",
    )
    parser.add_argument(
        "--server-start-timeout",
        type=int,
        default=180,
        help="Seconds to wait for the local server to come up.",
    )
    parser.add_argument(
        "--server-log-file",
        default=str(Path.home() / ".cache" / "mlx_web_chat" / "server.log"),
        help="Log file for an auto-started server.",
    )
    parser.add_argument(
        "--server-extra-args",
        default="",
        help='Extra args forwarded to `python -m mlx_lm server`, for example \'--chat-template-args {"enable_thinking":false}\'.',
    )
    parser.add_argument(
        "--quiet-tools",
        action="store_true",
        help="Do not print tool calls to stderr.",
    )
    return parser.parse_args()


def print_help() -> None:
    print("Commands:")
    print("  /quit          Exit")
    print("  /reset         Clear the conversation")
    print("  /web on|off    Enable or disable web tools")
    print("  /max-tokens N  Change the reply token limit for future turns")
    print("  /multiline     Enter multiline compose mode, finish with /end")
    print("  /file PATH     Send the contents of a file as the next user message")
    print("  /help          Show this help")


def read_multiline_message() -> str:
    print("[info] multiline mode; finish with /end on its own line", file=sys.stderr)
    lines: list[str] = []
    while True:
        try:
            line = input(".. ")
        except EOFError:
            print(file=sys.stderr)
            break
        if line.strip() == "/end":
            break
        lines.append(line)
    return "\n".join(lines).strip()


def main() -> int:
    args = parse_args()
    base_url = f"http://{args.host}:{args.port}"

    server_manager: Optional[ServerManager] = None
    if not args.no_auto_server and not server_health(base_url):
        server_manager = ServerManager(
            model=args.model,
            host=args.host,
            port=args.port,
            log_file=Path(args.server_log_file).expanduser().resolve(),
            start_timeout=args.server_start_timeout,
            extra_args=shlex.split(args.server_extra_args),
        )
        print(
            f"[info] Starting mlx_lm.server for {args.model} on {base_url} ...",
            file=sys.stderr,
        )
        server_manager.ensure_running()
    elif not server_health(base_url):
        raise RuntimeError(
            f"mlx_lm.server is not reachable at {base_url}. "
            "Start it first or remove --no-auto-server."
        )

    chat_template_kwargs = None
    if args.chat_template_kwargs:
        chat_template_kwargs = json.loads(args.chat_template_kwargs)

    chat = MLXWebChat(
        base_url=base_url,
        model=args.model,
        system_prompt=args.system_prompt,
        max_tokens=args.max_tokens,
        temperature=args.temperature,
        top_p=args.top_p,
        max_tool_rounds=args.max_tool_rounds,
        chat_template_kwargs=chat_template_kwargs,
        web_enabled=not args.no_web,
        always_web=args.always_web,
        always_web_results=args.always_web_results,
        always_web_open_results=args.always_web_open_results,
        always_web_max_chars=args.always_web_max_chars,
        verbose_tools=not args.quiet_tools,
    )

    try:
        if args.prompt is not None:
            try:
                result = chat.run_turn(args.prompt)
            except Exception as exc:  # noqa: BLE001
                print(f"[error] {exc}", file=sys.stderr)
                return 1
            if result.text:
                print(result.text)
            return 0

        print(f"[info] Connected to {base_url} with model {args.model}", file=sys.stderr)
        print_help()
        while True:
            try:
                user_text = input("\n>> ").strip()
            except EOFError:
                print()
                break

            if not user_text:
                continue
            if user_text == "/quit":
                break
            if user_text == "/reset":
                chat.reset()
                print("[info] conversation reset", file=sys.stderr)
                continue
            if user_text == "/help":
                print_help()
                continue
            if user_text == "/multiline":
                user_text = read_multiline_message()
                if not user_text:
                    continue
            if user_text.startswith("/web "):
                state = user_text.split(None, 1)[1].strip().lower()
                if state not in {"on", "off"}:
                    print("[error] use /web on or /web off", file=sys.stderr)
                    continue
                chat.web_enabled = state == "on"
                print(f"[info] web tools {'enabled' if chat.web_enabled else 'disabled'}", file=sys.stderr)
                continue
            if user_text.startswith("/alwaysweb "):
                print(
                    "[info] /alwaysweb is deprecated. Web tool use is already forced whenever /web is on.",
                    file=sys.stderr,
                )
                continue
            if user_text.startswith("/max-tokens "):
                raw_value = user_text.split(None, 1)[1].strip()
                try:
                    new_value = int(raw_value)
                except ValueError:
                    print("[error] /max-tokens requires an integer", file=sys.stderr)
                    continue
                if new_value <= 0:
                    print("[error] /max-tokens must be > 0", file=sys.stderr)
                    continue
                chat.max_tokens = new_value
                print(f"[info] max_tokens set to {chat.max_tokens}", file=sys.stderr)
                continue
            if user_text.startswith("/file "):
                raw_path = user_text.split(None, 1)[1].strip()
                path = Path(raw_path).expanduser()
                if not path.exists():
                    print(f"[error] file not found: {path}", file=sys.stderr)
                    continue
                user_text = path.read_text(encoding="utf-8")
                print(f"[info] loaded {len(user_text)} characters from {path}", file=sys.stderr)
                if not user_text.strip():
                    print("[error] file is empty", file=sys.stderr)
                    continue

            try:
                result = chat.run_turn(user_text)
            except Exception as exc:  # noqa: BLE001
                print(f"[error] {exc}", file=sys.stderr)
                continue
            if result.text:
                print(result.text)
            else:
                print("[warning] model returned no visible text", file=sys.stderr)

    finally:
        if server_manager is not None:
            server_manager.stop()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
