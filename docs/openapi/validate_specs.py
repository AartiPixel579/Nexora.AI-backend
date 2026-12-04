"""Validate the OpenAPI contracts in docs/openapi (B06 - Kiran).

Checks every *.yaml file in this folder:
1. valid OpenAPI 3.0.3 (official JSON Schema, bundled with drf-spectacular)
2. no duplicate keys (normal YAML loading silently keeps only the last one)
3. every local $ref (#/components/...) points to something that exists
4. every operation: unique operationId, at least one tag, an explicit `security`
   entry and at least one 2xx response; paths start with /v1/, /internal/v1/ or /health/
5. internal endpoints (/internal/v1/...) accept only serviceToken and have x-internal: true
6. x-roles only use known roles
7. the shared parts (error format, pagination, security schemes) are identical in all files

Run it with the docker command in docs/openapi/README.md (Docker Desktop running).
"""

from __future__ import annotations

import json
import sys
from importlib.resources import files
from pathlib import Path

import jsonschema
import yaml

HERE = Path(__file__).resolve().parent
HTTP_METHODS = ("get", "put", "post", "patch", "delete", "options", "head")
PATH_PREFIXES = ("/v1/", "/internal/v1/", "/health/")
ROLES = {"owner", "admin", "knowledge_editor", "agent", "viewer"}
SHARED = {
    "schemas": ["Error", "ErrorBody", "PageMeta"],
    "parameters": ["Page", "PageSize"],
    "responses": [
        "ValidationError",
        "NotAuthenticated",
        "PermissionDenied",
        "NotFound",
        "Conflict",
        "TooManyRequests",
        "InternalError",
        "ServiceUnavailable",
    ],
    "securitySchemes": [
        "userJwt",
        "secretApiKey",
        "publishableKey",
        "conversationToken",
        "serviceToken",
    ],
}
MISSING = object()


# ------------------------------------------------------------------ YAML loading


class UniqueKeyLoader(yaml.SafeLoader):
    """A YAML loader that refuses duplicate keys."""


def _construct_mapping(loader, node, deep=False):
    mapping = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in mapping:
            raise yaml.constructor.ConstructorError(
                None, None, f"duplicate key {key!r}", key_node.start_mark
            )
        mapping[key] = loader.construct_object(value_node, deep=deep)
    return mapping


UniqueKeyLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_mapping)


def load_openapi_json_schema() -> dict:
    folder = files("drf_spectacular") / "validation"
    for entry in folder.iterdir():
        if entry.name.startswith("openapi_3_0") and entry.name.endswith(".json"):
            return json.loads(entry.read_text(encoding="utf-8"))
    sys.exit("Could not find the OpenAPI 3.0 JSON Schema inside drf-spectacular.")


# ------------------------------------------------------------------ helpers


def iter_refs(node, where="#"):
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "$ref" and isinstance(value, str):
                yield where, value
            else:
                yield from iter_refs(value, f"{where}/{key}")
    elif isinstance(node, list):
        for index, value in enumerate(node):
            yield from iter_refs(value, f"{where}/{index}")


def resolve(spec, ref):
    node = spec
    for part in ref[2:].split("/"):
        part = part.replace("~1", "/").replace("~0", "~")
        if not isinstance(node, dict) or part not in node:
            return MISSING
        node = node[part]
    return node


# ------------------------------------------------------------------ checks


def check_file(
    path: Path, openapi_schema: dict, operation_ids: dict
) -> tuple[dict | None, list[str]]:
    errors: list[str] = []
    try:
        spec = yaml.load(path.read_text(encoding="utf-8"), Loader=UniqueKeyLoader)
    except yaml.YAMLError as exc:
        return None, [f"YAML error: {exc}"]

    if not isinstance(spec, dict):
        return None, ["file is empty or not a YAML mapping"]
    if spec.get("openapi") != "3.0.3":
        errors.append(f"'openapi' must be \"3.0.3\", got {spec.get('openapi')!r}")

    validator_cls = jsonschema.validators.validator_for(openapi_schema)
    for error in list(validator_cls(openapi_schema).iter_errors(spec))[:20]:
        location = "/".join(str(p) for p in error.absolute_path) or "(root)"
        errors.append(f"OpenAPI schema: at {location}: {error.message[:300]}")

    for where, ref in iter_refs(spec):
        if not ref.startswith("#/"):
            errors.append(f"{where}: only local $refs are allowed, got {ref!r}")
        elif resolve(spec, ref) is MISSING:
            errors.append(f"{where}: $ref {ref!r} does not exist")

    for url, item in (spec.get("paths") or {}).items():
        if not url.startswith(PATH_PREFIXES):
            errors.append(f"path {url!r} must start with one of {PATH_PREFIXES}")
        is_internal = url.startswith("/internal/")
        for method in HTTP_METHODS:
            operation = (item or {}).get(method)
            if operation is None:
                continue
            name = f"{method.upper()} {url}"
            op_id = operation.get("operationId")
            if not op_id:
                errors.append(f"{name}: missing operationId")
            elif op_id in operation_ids:
                errors.append(
                    f"{name}: operationId {op_id!r} already used in {operation_ids[op_id]}"
                )
            else:
                operation_ids[op_id] = f"{path.name} {name}"
            if not operation.get("tags"):
                errors.append(f"{name}: needs at least one tag")
            if "security" not in operation:
                errors.append(f"{name}: needs an explicit 'security' entry ([] for public)")
            responses = operation.get("responses") or {}
            if any(not isinstance(code, str) for code in responses):
                errors.append(f'{name}: response codes must be quoted strings, e.g. "200"')
            if not any(str(code).startswith("2") for code in responses):
                errors.append(f"{name}: needs at least one 2xx response")
            if is_internal:
                if operation.get("security") != [{"serviceToken": []}]:
                    errors.append(f"{name}: internal endpoints accept only serviceToken")
                if operation.get("x-internal") is not True:
                    errors.append(f"{name}: internal endpoints need x-internal: true")
            unknown_roles = set(operation.get("x-roles", [])) - ROLES
            if unknown_roles:
                errors.append(f"{name}: unknown roles in x-roles: {sorted(unknown_roles)}")

    components = spec.get("components") or {}
    for section, names in SHARED.items():
        for shared_name in names:
            if shared_name not in (components.get(section) or {}):
                errors.append(f"shared component components/{section}/{shared_name} is missing")

    return spec, errors


def check_shared_identical(specs: dict[str, dict]) -> list[str]:
    errors: list[str] = []
    names = sorted(specs)
    if len(names) < 2:
        return errors
    first = names[0]
    for section, shared_names in SHARED.items():
        for shared_name in shared_names:
            reference = (specs[first].get("components") or {}).get(section, {}).get(shared_name)
            for other in names[1:]:
                value = (specs[other].get("components") or {}).get(section, {}).get(shared_name)
                if value != reference:
                    errors.append(
                        f"components/{section}/{shared_name} differs between {first} and {other}"
                    )
    return errors


def main() -> int:
    openapi_schema = load_openapi_json_schema()
    yaml_files = sorted(HERE.glob("*.yaml"))
    if not yaml_files:
        print("No *.yaml files found.")
        return 1

    operation_ids: dict[str, str] = {}
    specs: dict[str, dict] = {}
    failed = False
    for path in yaml_files:
        spec, errors = check_file(path, openapi_schema, operation_ids)
        if spec is not None:
            specs[path.name] = spec
        if errors:
            failed = True
            print(f"FAIL {path.name}")
            for error in errors:
                print(f"     - {error}")
        else:
            count = sum(
                1
                for item in (spec.get("paths") or {}).values()
                for method in HTTP_METHODS
                if method in (item or {})
            )
            print(f"OK   {path.name} ({count} operations)")

    shared_errors = check_shared_identical(specs)
    if shared_errors:
        failed = True
        print("FAIL shared components")
        for error in shared_errors:
            print(f"     - {error}")

    print("\nAll specs are valid." if not failed else "\nValidation FAILED.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
