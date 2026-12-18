"""Write the typed clients agents script the API with, from its OpenAPI document.

Each operation becomes one method named after its handler, each model a typed
dictionary (Python) or a type (TypeScript), so a script sees in its editor and
type checker what the API takes and answers. The methods add nothing of their
own: the API decides what a caller may do and answers in its own words.
"""

import json
import keyword
import re
import subprocess
import textwrap

from generate_pipeline_types import (
    METHODS,
    compacted,
    declarations,
    present,
    reachable,
    typescript,
)

# Pushing readings takes a source's own ingest token and a raw body; it is no
# agent's work, and a device or collector sends it.
LEFT_OUT_TAGS = {"ingest"}


def operations(document: dict) -> list[dict]:
    """The operations under /v1 the clients offer, in the document's order."""
    found = []
    for path, item in document["paths"].items():
        if not path.startswith("/v1/"):
            continue
        for method in METHODS:
            operation = item.get(method)
            if operation is None or LEFT_OUT_TAGS & set(operation.get("tags", [])):
                continue
            outside = [
                parameter["name"]
                for parameter in operation.get("parameters", [])
                if parameter["in"] not in {"path", "query"}
            ]
            if outside:
                raise SystemExit(
                    f"{operation['operationId']} takes {', '.join(outside)} outside "
                    "its path and query, which the clients cannot send yet."
                )
            found.append(operation | {"path": path, "method": method.upper()})
    return found


def answer(operation: dict) -> tuple[dict | None, bool]:
    """The schema of the successful JSON answer, and whether text may come instead."""
    for status, response in operation["responses"].items():
        if status.startswith("2"):
            content = response.get("content", {})
            return content.get("application/json", {}).get("schema"), (
                "text/csv" in content
            )
    return None, False


def body(operation: dict) -> tuple[str, dict, bool] | None:
    """The body's media type, schema and whether it is required."""
    request = operation.get("requestBody")
    if request is None:
        return None
    [(media, content)] = request["content"].items()
    return media, content.get("schema", {}), request.get("required", False)


def summary(operation: dict) -> str:
    access = operation.get("x-agent-access")
    keys = f"agent keys: {access}" if access else "members only, not agent keys"
    return f"`{operation['method']} {operation['path']}` · {keys}"


def name(text: str) -> str:
    """A Python name for a model or a parameter."""
    found = re.sub(r"\W", "_", text)
    return found + "_" if keyword.iskeyword(found) else found


# Python ------------------------------------------------------------------------


def python(schema: dict) -> str:
    if "$ref" in schema:
        return name(schema["$ref"].rsplit("/", 1)[-1])
    if "const" in schema:
        return f"Literal[{literal(schema['const'])}]"
    if "enum" in schema:
        return f"Literal[{', '.join(literal(item) for item in schema['enum'])}]"
    alternatives = schema.get("anyOf", schema.get("oneOf"))
    if alternatives:
        return " | ".join(dict.fromkeys(python(item) for item in alternatives))
    if combined := schema.get("allOf"):
        if len(combined) == 1:
            return python(combined[0])
        raise SystemExit(
            f"Cannot represent multi-item allOf schema in Python SDK: {combined!r}"
        )
    kind = schema.get("type")
    if isinstance(kind, list):
        return " | ".join(python(schema | {"type": item}) for item in kind)
    simple = {
        "null": "None",
        "integer": "int",
        "number": "float",
        "string": "str",
        "boolean": "bool",
    }
    if kind in simple:
        return simple[kind]
    return python_container(schema)


def python_container(schema: dict) -> str:
    kind = schema.get("type")
    if kind == "array":
        if "prefixItems" in schema:
            items = ", ".join(python(item) for item in schema["prefixItems"])
            return f"tuple[{items}]"
        return f"list[{python(schema.get('items', {}))}]"
    if kind == "object":
        additional = schema.get("additionalProperties")
        if isinstance(additional, dict) and additional and not schema.get("properties"):
            return f"dict[str, {python(additional)}]"
        return "dict[str, Any]"
    return "Any"


def literal(value) -> str:
    return "None" if value is None else repr(value)


def docstring(text: str, indent: str) -> str:
    text = text.strip().replace("\\", "\\\\").replace('"""', '\\"\\"\\"')
    if not text:
        return ""
    lines = wrapped(text, indent, '"""')
    if len(lines) == 1:
        return f'{indent}"""{lines[0]}"""\n'
    joined = "\n".join(f"{indent}{line}" if line else "" for line in lines)
    return f'{indent}"""{joined.lstrip()}\n{indent}"""\n'


def wrapped(text: str, indent: str, mark: str = "") -> list[str]:
    """Lines of at most the line length, each of a long one wrapped on its own."""
    found = []
    for line in text.strip().splitlines():
        found += textwrap.wrap(
            line,
            LINE - len(indent) - len(mark),
            break_long_words=False,
            break_on_hyphens=False,
        ) or [""]
    return found


LINE = 88


def comment(text: str, indent: str) -> str:
    return "".join(
        f"{indent}# {line}".rstrip() + "\n" for line in wrapped(text, indent, "# ")
    )


def python_model(model: str, schema: dict) -> str:
    properties = schema.get("properties")
    if schema.get("type") != "object" or not properties:
        text = f"type {name(model)} = {python(schema)}\n"
        if schema.get("description"):
            text = comment(schema["description"], "") + text
        return text
    required = set(schema.get("required", []))
    text = f"class {name(model)}(TypedDict):\n"
    text += docstring(schema.get("description", ""), "    ")
    for field, value in properties.items():
        if value.get("description"):
            text += comment(value["description"], "    ")
        kind = python(value)
        text += (
            f"    {field}: {kind if field in required else f'NotRequired[{kind}]'}\n"
        )
    return text


def answered_models(document: dict) -> tuple[set[str], set[str]]:
    """Models the API answers with, and those it also reads."""
    definitions = document["components"]["schemas"]
    responses, requests = [], []
    for item in document["paths"].values():
        for method in METHODS:
            operation = item.get(method)
            if operation is None:
                continue
            responses += [
                response
                for status, response in operation["responses"].items()
                if status.startswith("2")
            ]
            requests += [
                operation.get("requestBody", {}),
                operation.get("parameters", []),
            ]
    return reachable(responses, definitions), reachable(requests, definitions)


def model_schemas(document: dict) -> dict[str, dict]:
    """Model schemas for both clients: tighten response-only models, keeping
    compacted fields and request-body defaults optional."""
    definitions = document["components"]["schemas"]
    answered, read = answered_models(document)
    compact = compacted()
    return {
        model: (
            present(schema, model in compact) if model in answered - read else schema
        )
        for model, schema in sorted(definitions.items())
    }


def python_method(operation: dict) -> str:
    parameters = operation.get("parameters", [])
    path_names = [item["name"] for item in parameters if item["in"] == "path"]
    queries = [item for item in parameters if item["in"] == "query"]
    signature = ["self"]
    signature += [f"{name(item)}: str" for item in path_names]
    sent = body(operation)
    if sent:
        media, schema, required = sent
        kind = "str | bytes" if media == "text/csv" else python(schema)
        if required:
            signature.append(f"body: {kind}")
        else:
            optional = kind if kind.endswith("| None") else f"{kind} | None"
            signature.append(f"body: {optional} = None")
    if queries:
        signature += ["*", *python_queries(queries)]
    schema, text = answer(operation)
    if schema is None and text:
        returned = "str"
    else:
        returned = "None" if schema is None else python(schema)
        if text:
            returned += " | str"
    path = operation["path"]
    for item in path_names:
        path = path.replace("{" + item + "}", "{_segment(" + name(item) + ")}")
    call = [f'"{operation["method"]}"', f'f"{path}"' if path_names else f'"{path}"']
    if queries:
        pairs = ", ".join(f'"{item["name"]}": {name(item["name"])}' for item in queries)
        call.append(f"query={{{pairs}}}")
    if sent:
        call.append("body=body")
        if sent[0] != "application/json":
            call.append(f'media="{sent[0]}"')
    described = operation.get("description") or operation.get("summary", "")
    text = (
        f"    def {operation['operationId']}({', '.join(signature)}) -> {returned}:\n"
    )
    text += docstring(f"{described.strip()}\n\n{summary(operation)}", "        ")
    text += f"        return self._call({', '.join(call)})\n"
    return text


def python_queries(queries: list[dict]) -> list[str]:
    """Query parameters as keywords, the required ones first; a time may be a
    ``datetime``."""
    found = []
    for item in sorted(queries, key=lambda item: not item.get("required", False)):
        kind = python(item.get("schema", {}))
        if kind in {"str", "str | None"} and "date-time" in json.dumps(item["schema"]):
            kind = kind.replace("str", "str | datetime")
        if item.get("required"):
            found.append(f"{name(item['name'])}: {kind}")
        else:
            optional = kind if kind.endswith("| None") else f"{kind} | None"
            found.append(f"{name(item['name'])}: {optional} = None")
    return found


def python_client(document: dict) -> str:
    models = "\n\n".join(
        python_model(model, schema) for model, schema in model_schemas(document).items()
    )
    methods = "\n".join(python_method(item) for item in operations(document))
    text = f'''# Generated by backend/scripts/generate_pipeline_types.py; do not edit.
"""Every model and operation of the Aberration API under /v1, typed.

``Operations`` holds one method per operation, named after it in the OpenAPI
document; ``aberration.Client`` sends them. A model is a ``TypedDict``: answers
are plain JSON dictionaries and lists, and bodies are written as dictionaries.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal, NotRequired, TypedDict
from urllib.parse import quote


def _segment(value: str) -> str:
    return quote(str(value), safe="")


{models}


class Operations:
    """One method per operation of the API."""

    def _call(
        self,
        method: str,
        path: str,
        *,
        query: dict[str, Any] | None = None,
        body: Any = None,
        media: str = "application/json",
    ) -> Any:
        raise NotImplementedError

{methods}'''
    return formatted(text)


def formatted(text: str) -> str:
    return subprocess.run(
        ["ruff", "format", "--stdin-filename", "api.py", "-"],
        input=text,
        capture_output=True,
        text=True,
        check=True,
    ).stdout


# TypeScript --------------------------------------------------------------------


def typescript_signature(
    path_names: list[str],
    sent: tuple[str, dict, bool] | None,
    queries: list[dict],
) -> list[str]:
    needed = any(item.get("required") for item in queries)
    signature = [f"{item}: string" for item in path_names]
    if sent:
        media, schema, required = sent
        kind = "string | Blob" if media == "text/csv" else typescript(schema)
        if required:
            signature.append(f"body: {kind}")
        elif needed:
            signature.append(f"body: {kind} | undefined")
        else:
            signature.append(f"body?: {kind}")
    if queries:
        fields = "; ".join(
            f"{item['name']}{'' if item.get('required') else '?'}: "
            f"{typescript(item.get('schema', {}))}"
            for item in queries
        )
        signature.append(f"query: {{ {fields} }}" + ("" if needed else " = {}"))
    return signature


def typescript_method(operation: dict) -> str:
    parameters = operation.get("parameters", [])
    path_names = [item["name"] for item in parameters if item["in"] == "path"]
    queries = [item for item in parameters if item["in"] == "query"]
    sent = body(operation)
    signature = typescript_signature(path_names, sent, queries)
    schema, text = answer(operation)
    if schema is None and text:
        returned = "string"
    else:
        returned = "void" if schema is None else typescript(schema)
        if text:
            returned += " | string"
    path = operation["path"]
    for item in path_names:
        path = path.replace("{" + item + "}", "${segment(" + item + ")}")
    options = []
    if queries:
        options.append("query")
    if sent:
        options.append("body")
        if sent[0] != "application/json":
            options.append(f'media: "{sent[0]}"')
    call = f'"{operation["method"]}", `{path}`'
    if options:
        call += ", { " + ", ".join(options) + " }"
    described = (operation.get("description") or operation.get("summary", "")).strip()
    lines = [*described.splitlines(), "", summary(operation)]
    doc = "\n".join(f"   * {line}".rstrip() for line in lines).replace("*/", "*\\/")
    head = f"{operation['operationId']}({', '.join(signature)})"
    return (
        f"  /**\n{doc}\n   */\n"
        f"  {head}: Promise<{returned}> {{\n"
        f"    return this.call({call});\n"
        "  }\n"
    )


TYPESCRIPT_CLIENT = """
export class ApiError extends Error {
  readonly status: number;
  readonly detail: unknown;
  readonly operation: string;

  constructor(status: number, detail: unknown, operation: string) {
    const said = typeof detail === "string" ? detail : JSON.stringify(detail);
    super(`${operation} answered ${status}: ${said}`);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
    this.operation = operation;
  }
}

function segment(value: string): string {
  return encodeURIComponent(String(value));
}

export interface ClientOptions {
  /** The API's base, such as https://<dashboard>/api, without /v1. */
  url: string;
  /** An agent's key (offkey_…) or a member's access token. */
  key: string;
  fetch?: typeof fetch;
}

/**
 * Every operation of the Aberration API under /v1, named after it in the
 * OpenAPI document. Answers are the API's JSON; a refusal throws ApiError
 * with the API's `detail`.
 */
export class Client {
  private readonly url: string;
  private readonly key: string;
  private readonly send: typeof fetch;

  constructor(options: ClientOptions) {
    this.url = options.url.replace(/\\/+$/, "");
    this.key = options.key;
    this.send = options.fetch ?? globalThis.fetch.bind(globalThis);
  }

  private async call(
    method: string,
    path: string,
    options: { query?: Record<string, unknown>; body?: unknown; media?: string } = {},
  ): Promise<never> {
    const search = new URLSearchParams();
    for (const [name, value] of Object.entries(options.query ?? {})) {
      for (const item of Array.isArray(value) ? value : [value]) {
        if (item !== undefined && item !== null) search.append(name, String(item));
      }
    }
    const headers: Record<string, string> = { Authorization: `Bearer ${this.key}` };
    let body: BodyInit | undefined;
    if (options.body !== undefined) {
      headers["Content-Type"] = options.media ?? "application/json";
      body = options.media ? (options.body as BodyInit) : JSON.stringify(options.body);
    }
    const query = search.toString() ? `?${search}` : "";
    const address = `${this.url}${path}${query}`;
    const response = await this.send(address, { method, headers, body });
    const text = await response.text();
    const json = response.headers
      .get("content-type")
      ?.toLowerCase()
      .includes("application/json");
    let answer: unknown = text || undefined;
    if (json && text) {
      try {
        answer = JSON.parse(text);
      } catch {
        answer = text;
      }
    }
    if (!response.ok) {
      const detail =
        typeof answer === "object" && answer !== null && "detail" in answer
          ? (answer as { detail: unknown }).detail
          : answer;
      throw new ApiError(response.status, detail, `${method} ${path}`);
    }
    return answer as never;
  }

"""


def typescript_client(document: dict) -> str:
    types = (
        "// Generated by backend/scripts/generate_pipeline_types.py; do not edit.\n\n"
        + declarations(model_schemas(document))
    )
    methods = "\n".join(typescript_method(item) for item in operations(document))
    return f"{types}{TYPESCRIPT_CLIENT}{methods}}}\n"
