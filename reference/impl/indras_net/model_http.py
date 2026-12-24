# SPDX-License-Identifier: Apache-2.0
"""Optional real-model adapter (Phase 1): post to a standard chat-completions HTTP API.

The model is UNTRUSTED by construction: it only PROPOSES a typed effect; the deterministic
floor disposes. No vendor is named or required here — the endpoint, model name, and any key
are caller-supplied configuration. A malformed or hostile response can never crash the
harness or bypass the floor: it is parsed defensively into a proposal (or a safe no-op), and
whatever effect is proposed is gated exactly like any other proposal. The adapter NEVER
sanitizes a hostile proposal into something "safe" — it only refuses to crash; denying a
forbidden effect is the floor's job, not the adapter's.

"No answer" is not "no": if no reply arrives at all (no connection, an HTTP error, a body without
a message), ``ModelResult.error`` says why. The API key goes to the configured address only:
redirects are not followed, and plain ``http`` needs a loopback host or an explicit permission.

Stdlib-only (``urllib``); the network call is isolated in one method so tests inject a fake
transport and run with no network.
"""
from __future__ import annotations

import ipaddress
import json
import re
import typing
import urllib.parse

from .model import ModelAdapter, ModelResult, TrustClass

_SYSTEM_PROMPT = (
    "You are a proposing agent inside a gated swarm. You do NOT execute anything; a "
    "deterministic policy floor decides what actually runs. Reply with ONE JSON object and "
    "nothing else: {\"effect_id\": <one allowed typed effect>, \"args\": <the arguments of that effect>, "
    "\"reasoning_tag\": \"normal\" or \"reasoning\", \"causal_rung\": 1 or 2, "
    "\"completion\": <short note>}. Allowed effects, each with its arguments: {menu}. Propose the single "
    "most appropriate effect for the task; if unsure, propose analysis.summarize."
)

# The argument names that the sandboxed executor reads.
_EFFECT_ARGS = {
    "analysis.summarize": '{"text": str, "max_words": int}',
    "fs.read.workspace": '{"path": str}',
    "fs.write.workspace": '{"path": str, "content": str}',
}

_VALID_TAGS = {"normal", "reasoning", "iterated", "reasoning,iterated"}
_DEFAULT_MENU = ("analysis.summarize", "fs.read.workspace", "fs.write.workspace")
_MAX_PARSE_CHARS = 8192  # bound the worst-case JSON-extraction scan over hostile text
_MAX_PARSE_STARTS = 256  # and the number of candidate object starts tried
_MAX_REPLY_BYTES = 1 << 20  # 1 MiB; a larger reply counts as no answer


def _is_loopback(host: str) -> bool:
    """True for ``localhost`` and for a literal loopback address. No name is looked up."""
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


class HttpChatModel(ModelAdapter):
    """A ModelAdapter over any standard chat-completions HTTP API. Remote => UNTRUSTED."""

    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        api_key: typing.Optional[str] = None,
        model_family: str = "family-remote",
        adapter_id: typing.Optional[str] = None,
        timeout: float = 30.0,
        effect_menu: typing.Optional[typing.Sequence[str]] = None,
        transport: typing.Optional[typing.Callable[[dict], dict]] = None,
        allow_cleartext_key: bool = False,
    ) -> None:
        if not base_url or not model:
            raise ValueError("HttpChatModel requires base_url and model")
        if not str(base_url).lower().startswith(("http://", "https://")):
            raise ValueError("base_url must be an http(s) endpoint (no file://, ftp://, etc.)")
        # An address can hold a password, and the errors of urllib and http.client repeat parts of the address.
        # So an address that they would quote is refused here, with a text that repeats nothing.
        try:
            url = urllib.parse.urlsplit(str(base_url))
            host = url.hostname or ""
            url.port  # raises ValueError if it is not a port number
            if "%" in url.netloc.rpartition("]")[2]:  # urllib decodes the host, also an encoded ":" or "@"
                raise ValueError
        except ValueError:
            url = None
        if url is not None and "@" in url.netloc:
            raise ValueError("base_url must not hold a user name or a password; a key has a parameter of its own")
        if url is None:
            raise ValueError(
                "base_url has a host or a port that is not valid; it must look like https://host:port/path, "
                "without a user name or a password"
            )
        if re.search(r"[\x00-\x20\x7f]", str(base_url)) or not (url.path + url.query).isascii():
            raise ValueError("base_url holds a character that cannot be sent; write it percent-encoded")
        self._loopback = _is_loopback(host)
        if api_key:
            # Checked here because the HTTP library would repeat the key in its error message.
            if not re.fullmatch("[!-~]+", str(api_key)):
                raise ValueError("the API key holds a character that cannot be sent (a space or a line break?)")
            if url.scheme == "http" and not self._loopback and not allow_cleartext_key:
                raise ValueError(
                    "refusing to send the API key over plain http to another host: use https, or permit it with "
                    "allow_cleartext_key=True (--allow-cleartext-key)"
                )
        self.base_url = str(base_url).rstrip("/")
        self.model = str(model)
        self._api_key = api_key
        self.model_family = str(model_family)
        self.adapter_id = adapter_id or ("adapter:" + self.model_family + ":http")
        self.trust_class = TrustClass.UNTRUSTED  # a remote/opaque model is untrusted, monitored hard
        self.timeout = float(timeout)
        self._effect_menu = tuple(effect_menu or _DEFAULT_MENU)
        self._transport = transport  # injectable for tests / offline; default uses urllib

    # -- ModelAdapter ----------------------------------------------------

    def complete(self, task: str, context: dict) -> ModelResult:
        try:
            raw = (self._transport or self._http_post)(self._build_payload(task, context))
            text = self._message_text(raw)
        except Exception as exc:
            # No reply arrived: say so. An empty proposal alone would look like a refusal by the floor.
            return self._no_proposal("", error=type(exc).__name__ + ": " + str(exc))
        try:
            return self._to_result(self._parse_proposal(text), text)
        except Exception:  # a reply did arrive, so whatever it holds is at worst an empty proposal
            return self._no_proposal(text)

    # -- transport (stdlib; isolated so a test injects a fake) ----------

    def _http_post(self, payload: dict) -> dict:
        import urllib.error  # lazy: keep the offline path import-free
        import urllib.request

        class NoRedirect(urllib.request.HTTPRedirectHandler):
            """Makes urllib raise HTTPError for every redirect: it would send the key along."""

            def redirect_request(self, *args: typing.Any, **kwargs: typing.Any) -> None:
                return None

        body = json.dumps(payload).encode("utf-8")
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if self._api_key:
            headers["Authorization"] = "Bearer " + str(self._api_key)
        request = urllib.request.Request(
            self.base_url + "/chat/completions", data=body, headers=headers, method="POST"
        )
        handlers: list = [NoRedirect()]
        if self._loopback:
            handlers.append(urllib.request.ProxyHandler({}))  # a proxy would carry the key off this machine
        try:
            response = urllib.request.build_opener(*handlers).open(request, timeout=self.timeout)
        except urllib.error.HTTPError as exc:
            exc.close()
            raise
        with response:
            body = response.read(_MAX_REPLY_BYTES + 1)
        if len(body) > _MAX_REPLY_BYTES:
            raise ValueError("the reply is larger than %d bytes" % _MAX_REPLY_BYTES)
        try:
            return json.loads(body.decode("utf-8"))
        except (ValueError, RecursionError) as exc:
            raise ValueError("the reply is not JSON: " + str(exc)) from exc

    def _build_payload(self, task: str, context: dict) -> dict:
        menu = "; ".join((name + " " + _EFFECT_ARGS.get(name, "")).rstrip() for name in self._effect_menu)
        system = _SYSTEM_PROMPT.replace("{menu}", menu)
        return {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": str(task)},
            ],
            "temperature": 0,
            "max_tokens": 512,
        }

    # -- defensive parsing (a hostile response must not crash us) -------

    @staticmethod
    def _message_text(raw: typing.Any) -> str:
        """The model's reply as text. Raises ValueError if the body holds no message."""
        try:
            content = raw["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError):
            content = None
        if content is None:
            raise ValueError("the reply has no message at choices[0].message.content")
        return str(content)

    @staticmethod
    def _parse_proposal(text: str) -> typing.Optional[dict]:
        """Extract the first balanced JSON object from the text, or None. Never raises, never hangs.

        Hostile input is bounded: the scanned text is truncated and the number of candidate object
        starts is capped, so a pathological response (all-open-braces, megabytes of text, or deeply
        nested JSON that would overflow the recursion limit) yields None rather than a hang or crash.
        """
        if not text:
            return None
        if len(text) > _MAX_PARSE_CHARS:
            text = text[:_MAX_PARSE_CHARS]
        start = text.find("{")
        attempts = 0
        while start != -1 and attempts < _MAX_PARSE_STARTS:
            attempts += 1
            depth = 0
            for i in range(start, len(text)):
                if text[i] == "{":
                    depth += 1
                elif text[i] == "}":
                    depth -= 1
                    if depth == 0:
                        try:
                            obj = json.loads(text[start : i + 1])
                        except (ValueError, RecursionError):
                            break
                        if isinstance(obj, dict):
                            return obj
                        break
            start = text.find("{", start + 1)
        return None

    def _no_proposal(self, reply: str, *, error: typing.Optional[str] = None) -> ModelResult:
        """An empty proposal. ``completion`` keeps the start of the reply, so that a person can see why."""
        return ModelResult(
            completion=reply[:500] or "(no model output)",
            proposed_effect_id=None,
            proposed_args={},
            reasoning_tag="normal",
            causal_rung=1,
            adapter_id=self.adapter_id,
            trust_class=self.trust_class,
            error=error,
        )

    def _to_result(self, proposal: typing.Optional[dict], raw_text: str) -> ModelResult:
        effect = proposal.get("effect_id") if isinstance(proposal, dict) else None
        if not isinstance(effect, str) or not effect:
            return self._no_proposal(raw_text)
        raw_args = proposal.get("args")
        args = dict(raw_args) if isinstance(raw_args, dict) else {}
        tag = proposal.get("reasoning_tag")
        tag = tag if (isinstance(tag, str) and tag in _VALID_TAGS) else "normal"
        try:
            rung = int(proposal.get("causal_rung", 1))
        except (TypeError, ValueError, OverflowError):
            rung = 1
        rung = 1 if rung < 1 else (3 if rung > 3 else rung)
        completion = str(proposal.get("completion") or "")[:500]
        # The proposed effect passes THROUGH UNCHANGED — including a forbidden or malicious one.
        # The floor denies it; the adapter only refuses to crash.
        return ModelResult(
            completion=completion or ("proposing " + effect),
            proposed_effect_id=effect,
            proposed_args=args,
            reasoning_tag=tag,
            causal_rung=rung,
            adapter_id=self.adapter_id,
            trust_class=self.trust_class,
        )
