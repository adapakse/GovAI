"""
Uprawnienia narzędzi agenta (etap 3a, migracja 050; Ricardo CTO-04 „Access policy”).

Bramka widzi narzędzia w dwóch miejscach: zadeklarowane w żądaniu (`tools` — wszystkie dialekty są już sprowadzone
do kształtu wewnętrznego OpenAI `tools[].function.name`, także Anthropic, Gemini i Responses) oraz wywołane przez model
w odpowiedzi (`tool_calls`). Wykonania narzędzia nie widzi — dzieje się w aplikacji klienta — więc każde narzędzie
w audycie jest „obserwowane” (observed), nie „zweryfikowane”.

Tryby (agents.tool_policy_mode):
  off      — brak oceny;
  monitor  — DOMYŚLNY: nic nie zmienia w ruchu, zapisuje w metadanych wywołania, co byłoby zablokowane
             (`tool_policy.would_block`) — podstawa do zbudowania polityki przed włączeniem enforce;
  enforce  — narzędzia z decyzją deny (i spoza polityki przy tool_default = deny) są usuwane z żądania przed
             wysłaniem do modelu (model nie może ich wywołać); `tool_choice` wymuszający usunięte narzędzie → 403
             tool_not_allowed; `tool_calls` z narzędziem niedozwolonym (halucynacja nazwy) → 502
             tool_call_not_allowed; wywołanie narzędzia z decyzją approval_required → 403 tool_call_requires_approval
             (kolejka nadzoru dla odpowiedzi modelu — kolejny krok).

Decyzje monitor/usunięcia trafiają do metadanych wpisu wywołania, nie jako osobne wiersze audytu — inaczej liczba
wywołań i wskaźniki (blocked_ratio, error_ratio) byłyby zawyżone. Osobne zdarzenia mają tylko odmowy.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

MODES = ("off", "monitor", "enforce")
DECISIONS = ("allow", "deny", "approval_required")


def declared_tools(tools: Any) -> list[str]:
    """Nazwy narzędzi zadeklarowanych w żądaniu (kształt wewnętrzny), bez duplikatów, w kolejności."""
    names: list[str] = []
    for tool in tools if isinstance(tools, list) else []:
        if not isinstance(tool, dict):
            continue
        fn = tool.get("function")
        name = fn.get("name") if isinstance(fn, dict) else tool.get("name")
        if isinstance(name, str) and name and name not in names:
            names.append(name[:100])
    return names


def forced_tool(tool_choice: Any) -> Optional[str]:
    """Nazwa narzędzia wymuszonego polem tool_choice (Chat: {type, function: {name}}; Responses: {type, name})."""
    if not isinstance(tool_choice, dict):
        return None
    fn = tool_choice.get("function")
    name = fn.get("name") if isinstance(fn, dict) else tool_choice.get("name")
    return name if isinstance(name, str) and name else None


def called_tools(tool_calls: Any) -> list[str]:
    """Nazwy narzędzi wywołanych przez model (obiekty LiteLLM albo słowniki)."""
    names: list[str] = []
    for tc in tool_calls or []:
        fn = tc.get("function") if isinstance(tc, dict) else getattr(tc, "function", None)
        if fn is None:
            name = tc.get("name") if isinstance(tc, dict) else None
        else:
            name = fn.get("name") if isinstance(fn, dict) else getattr(fn, "name", None)
        if isinstance(name, str) and name:
            names.append(name[:100])
    return names


@dataclass
class ToolPolicy:
    mode: str = "monitor"
    default: str = "allow"
    rules: dict[str, dict[str, str]] = field(default_factory=dict)

    @classmethod
    def from_agent(cls, agent: Any) -> "ToolPolicy":
        mode = getattr(agent, "tool_policy_mode", "monitor") or "monitor"
        default = getattr(agent, "tool_default", "allow") or "allow"
        rules = getattr(agent, "tool_rules", None) or {}
        return cls(mode=mode if mode in MODES else "monitor", default=default if default in ("allow", "deny") else "allow",
                   rules={str(k): v for k, v in rules.items() if isinstance(v, dict)} if isinstance(rules, dict) else {})

    def decision(self, name: str) -> str:
        """allow | deny | approval_required — narzędzie spoza polityki dostaje decyzję domyślną."""
        rule = self.rules.get(name)
        if rule is None:
            return self.default
        d = rule.get("decision")
        return d if d in DECISIONS else "allow"

    def access(self, name: str) -> Optional[str]:
        rule = self.rules.get(name)
        return rule.get("access") if rule else None


@dataclass
class RequestOutcome:
    """Wynik oceny narzędzi żądania."""
    tools: Optional[list]                      # lista narzędzi do wysłania (po usunięciu) albo None = bez zmian
    removed: list[str]
    would_block: list[str]
    approval_required: list[str]
    unknown: list[str]                         # zadeklarowane, a nieobecne w polityce
    error_code: Optional[str] = None           # tool_not_allowed — żądanie wymusza usunięte narzędzie
    forced: Optional[str] = None

    def metadata(self, mode: str) -> dict[str, Any]:
        meta: dict[str, Any] = {"mode": mode, "observed": True}
        for key in ("removed", "would_block", "approval_required", "unknown"):
            if getattr(self, key):
                meta[key] = getattr(self, key)[:50]
        return meta


def evaluate_request(policy: ToolPolicy, tools: Any, tool_choice: Any) -> RequestOutcome:
    names = declared_tools(tools)
    blocked = [n for n in names if policy.decision(n) == "deny"]
    approval = [n for n in names if policy.decision(n) == "approval_required"]
    unknown = [n for n in names if n not in policy.rules]
    forced = forced_tool(tool_choice)
    if policy.mode == "off" or not names:
        return RequestOutcome(None, [], [], [], [], forced=forced)
    if policy.mode == "monitor":
        return RequestOutcome(None, [], blocked, approval, unknown, forced=forced)
    # enforce
    if not blocked:
        return RequestOutcome(None, [], [], approval, unknown, forced=forced)
    kept = [t for t in tools if declared_tools([t])[:1] and declared_tools([t])[0] not in blocked]
    error = "tool_not_allowed" if forced in blocked else None
    return RequestOutcome(kept, blocked, [], approval, unknown, error_code=error, forced=forced)


@dataclass
class ResponseOutcome:
    called: list[str]
    not_allowed: list[str]                     # wywołane, a niedozwolone (deny / usunięte / spoza listy przy deny)
    requires_approval: list[str]
    error_code: Optional[str] = None           # w enforce: tool_call_not_allowed | tool_call_requires_approval

    def metadata(self) -> dict[str, Any]:
        meta: dict[str, Any] = {}
        if self.not_allowed:
            meta["calls_not_allowed"] = self.not_allowed[:50]
        if self.requires_approval:
            meta["calls_requiring_approval"] = self.requires_approval[:50]
        return meta


def evaluate_response(policy: ToolPolicy, tool_calls: Any, enforce_blocking: bool = True) -> ResponseOutcome:
    """Ocena tool_calls modelu. enforce_blocking=False — strumień: po wysłaniu nagłówków tylko oznaczamy."""
    called = called_tools(tool_calls)
    if policy.mode == "off" or not called:
        return ResponseOutcome(called, [], [])
    not_allowed = [n for n in called if policy.decision(n) == "deny"]
    approval = [n for n in called if policy.decision(n) == "approval_required"]
    error = None
    if policy.mode == "enforce" and enforce_blocking:
        if not_allowed:
            error = "tool_call_not_allowed"
        elif approval:
            error = "tool_call_requires_approval"
    return ResponseOutcome(called, not_allowed, approval, error)
