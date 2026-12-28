"""Example tools the agent may call. Implement validation and sandboxing for any real tool.
"""
import ast
import math
import re
import os
import json
from datetime import date
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from .structured_logging import request_id_context

try:
    from tavily import TavilyClient
except ImportError:  # Keep non-search tools available without optional search dependencies.
    TavilyClient = None



def _evaluate_expression(expression: str) -> float:
    if len(expression) > 200:
        raise ValueError("expression is too long")

    tree = ast.parse(expression, mode="eval")

    def evaluate(node):
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            if not math.isfinite(node.value):
                raise ValueError("number must be finite")
            return node.value
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
            return +evaluate(node.operand) if isinstance(node.op, ast.UAdd) else -evaluate(node.operand)
        if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub, ast.Mult, ast.Div, ast.Pow)):
            left = evaluate(node.left)
            right = evaluate(node.right)
            if isinstance(node.op, ast.Add):
                return left + right
            if isinstance(node.op, ast.Sub):
                return left - right
            if isinstance(node.op, ast.Mult):
                return left * right
            if isinstance(node.op, ast.Div):
                return left / right
            if abs(right) > 100:
                raise ValueError("exponent is too large")
            return left ** right
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "sqrt":
            if len(node.args) != 1 or node.keywords:
                raise ValueError("sqrt accepts one positional argument")
            return math.sqrt(evaluate(node.args[0]))
        raise ValueError("unsupported expression")

    result = evaluate(tree.body)
    if not math.isfinite(result):
        raise ValueError("result must be finite")
    return result

class Tools:
    def __init__(self, *, ff_delegation=None, request_id=None):
        self.ff_delegation = ff_delegation
        self.request_id = request_id

    def calc(self, prompt: str) -> str:
        m = re.search(r"calculate\s+(.*)", prompt, re.I)
        expr = m.group(1) if m else prompt.strip()
        try:
            value = _evaluate_expression(expr)
            return f"Calculation result: {value}"
        except Exception as e:
            return f"Calculation failed: {e}"

    def _query_ff(self, tool: str, payload: dict) -> str:
        base_url = os.getenv("FF_BASE_URL", "http://127.0.0.1:8765").rstrip("/")
        token = os.getenv("FF_AGENT_TOKEN", "").strip()
        request_id = self.request_id or request_id_context.get()
        if not isinstance(self.ff_delegation, str) or not self.ff_delegation.strip():
            return "Baoview policy tool is unavailable: delegated request context is required."
        if not isinstance(request_id, str) or not request_id.strip():
            return "Baoview policy tool is unavailable: delegated request context is required."
        if not token:
            return "Baoview policy tool is unavailable: set FF_AGENT_TOKEN."
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        request = Request(
            f"{base_url}/api/internal/tools/{tool}",
            data=data,
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
                "X-Baoview-Delegation": self.ff_delegation,
                "X-Request-ID": request_id,
            },
            method="POST",
        )
        try:
            with urlopen(request, timeout=15) as response:
                result = json.load(response)
            return json.dumps(result, ensure_ascii=False, indent=2)
        except HTTPError as exc:
            return f"FF policy query failed: HTTP {exc.code}."
        except (URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
            return f"FF policy query failed: {exc}"

    def query_policies(self, arguments) -> str:
        if isinstance(arguments, str):
            arguments = {"query": arguments, "limit": 50}
        return self._query_ff("query_policies", arguments)

    def query_named_policy(self, arguments) -> str:
        return self._query_ff("query_named_policy", arguments)

    def get_family_summary(self, arguments) -> str:
        return self._query_ff("get_family_summary", {})

    def get_family_members(self, arguments) -> str:
        return self._query_ff("get_family_members", {})

    def get_member_insurance_summary(self, arguments) -> str:
        return self._query_ff("get_member_insurance_summary", arguments)

    def query_member_policies(self, arguments) -> str:
        if not isinstance(arguments, dict):
            arguments = {}
        payload = {
            key: arguments[key]
            for key in ("memberName", "policyType", "limit")
            if key in arguments
        }
        return self._query_ff("query_member_policies", payload)

    def query_self_policies(self, _arguments) -> str:
        return self._query_ff("query_self_policies", {})

    def query_related_member_policies(self, arguments) -> str:
        if not isinstance(arguments, dict):
            arguments = {}
        relationship = arguments.get("relationship")
        if relationship not in {"配偶", "子女", "父母"}:
            return "Baoview policy tool is unavailable: invalid family relationship."
        return self._query_ff(
            "query_related_member_policies",
            {"relationship": relationship},
        )

    def get_target_member_insurance_summary(self, arguments) -> str:
        return self._query_ff("get_target_member_insurance_summary", arguments)

    def get_upcoming_payments(self, arguments) -> str:
        if not isinstance(arguments, dict):
            arguments = {}
        return self._query_ff("get_upcoming_payments", arguments)

    def search_web(self, query: str) -> str:
        query = query.strip()
        if not query:
            return "Web search failed: query cannot be empty."

        tavily_api_key = os.getenv("TAVILY_API_KEY", "").strip()
        if not tavily_api_key:
            return "Web search is unavailable: set TAVILY_API_KEY to enable Tavily search."
        if TavilyClient is None:
            return "Web search is unavailable: install tavily-python to enable Tavily search."

        try:
            response = TavilyClient(api_key=tavily_api_key).search(
                query=query,
                max_results=5,
                search_depth="basic",
            )
        except Exception as exc:
            return f"Web search failed: {exc}"

        lines = [f"Search results for: {query}"]
        answer = response.get("answer")
        if answer:
            lines.extend(["", f"Answer: {answer}"])

        results = response.get("results", [])
        for index, result in enumerate(results[:5], start=1):
            title = result.get("title") or "Untitled result"
            url = result.get("url") or ""
            content = (result.get("content") or "").strip()
            if len(content) > 500:
                content = content[:497].rstrip() + "..."
            lines.extend(["", f"{index}. {title}"])
            if url:
                lines.append(f"URL: {url}")
            if content:
                lines.append(content)

        if not results and not answer:
            lines.extend(["", "No results found."])
        return "\n".join(lines)
