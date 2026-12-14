"""Static conformance check of the implementation against the approved Part 0 contract
(documentation/api/endpoint-schemas.md). Pure Python: it parses the document and the SOURCE
CODE (ast); it does NOT start the application or send requests. It catches silent drift in
endpoint paths, HTTP methods, success status codes, which auth scheme guards each route,
request/response field names and the error-code catalogue. It does not verify runtime behaviour."""

import ast
import json
import re
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
DOC = (BACKEND.parent / "documentation" / "api" / "endpoint-schemas.md").read_text(encoding="utf-8")

ROUTER_FILES = {  # file -> path prefix applied by app.main / api_router
    "app/api/health.py": "",
    "app/api/v1/users.py": "/api/v1",
    "app/api/v1/system.py": "/api/v1",
    "app/api/v1/projects.py": "/api/v1",
    "app/api/v1/devices.py": "/api/v1",
    "app/api/v1/device_comm.py": "/api/v1",
}
HTTP_METHODS = {"get", "post", "patch", "delete", "put"}


# ----------------------------------------------------------------------------- document parsing

def doc_endpoints():
    found = {}
    pattern = re.compile(r"^### (\d+\.\d+) `(GET|POST|PATCH|DELETE) (/[^`]+)`(.*)$", re.M)
    for section, method, path, tail in pattern.findall(DOC):
        status = re.search(r"→ (\d{3})", tail)
        auth = "public" if "(public)" in tail else "device" if "(device)" in tail else "user"
        found[(method.lower(), path)] = {
            "section": section, "status": int(status.group(1)) if status else 200, "auth": auth}
    return found


def doc_sections():
    sections, key = {}, None
    for line in DOC.splitlines(keepends=True):
        match = re.match(r"^### (\d+\.\d+)\b", line)
        if match:
            key = match.group(1)
            sections[key] = []
        elif line.startswith("## "):
            key = None
        if key:
            sections[key].append(line)
    return {k: "".join(v) for k, v in sections.items()}


def json_blocks(section_key):
    return re.findall(r"```json\n(.*?)\n```", doc_sections()[section_key], re.S)


# ----------------------------------------------------------------------------- source parsing

def route_table():
    routes = {}
    for relative, base in ROUTER_FILES.items():
        tree = ast.parse((BACKEND / relative).read_text(encoding="utf-8"))
        prefixes = {}
        for node in tree.body:
            if (isinstance(node, ast.Assign) and isinstance(node.value, ast.Call)
                    and getattr(node.value.func, "id", None) == "APIRouter"):
                prefix = ""
                for kw in node.value.keywords:
                    if kw.arg == "prefix":
                        prefix = kw.value.value
                prefixes[node.targets[0].id] = prefix
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for decorator in node.decorator_list:
                if not (isinstance(decorator, ast.Call) and isinstance(decorator.func, ast.Attribute)
                        and decorator.func.attr in HTTP_METHODS and isinstance(decorator.func.value, ast.Name)
                        and decorator.func.value.id in prefixes):
                    continue
                route_path = decorator.args[0].value if decorator.args else ""
                kwargs = {kw.arg: kw.value for kw in decorator.keywords}
                annotations = " ".join(ast.unparse(a.annotation) for a in node.args.args if a.annotation)
                auth = "device" if "DeviceCredentialDep" in annotations else "user" if "CurrentUser" in annotations else "public"
                status = kwargs["status_code"].value if "status_code" in kwargs else 200
                full = base + prefixes[decorator.func.value.id] + route_path
                routes[(decorator.func.attr, full)] = {"status": status, "auth": auth, "function": node.name}
    return routes


def class_fields(class_name):
    for path in (BACKEND / "app" / "schemas").glob("*.py"):
        for node in ast.parse(path.read_text(encoding="utf-8")).body:
            if isinstance(node, ast.ClassDef) and node.name == class_name:
                return {n.target.id for n in node.body
                        if isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name) and not n.target.id.startswith("_")}
    raise AssertionError(f"schema class {class_name} not found")


# ----------------------------------------------------------------------------- tests

def test_document_json_examples_are_valid_json():
    sections = doc_sections()
    assert len(sections) >= 20
    for key in sections:
        for block in json_blocks(key):
            json.loads(block)  # raises if an example in the contract is malformed


def test_every_documented_endpoint_exists_and_nothing_undocumented_is_exposed():
    documented, implemented = doc_endpoints(), route_table()
    assert len(documented) == 18, sorted(documented)  # every endpoint listed in endpoint-schemas.md
    assert set(documented) == set(implemented), {
        "documented but missing": sorted(set(documented) - set(implemented)),
        "implemented but undocumented": sorted(set(implemented) - set(documented))}


def test_success_status_codes_match():
    documented, implemented = doc_endpoints(), route_table()
    for key, spec in documented.items():
        assert implemented[key]["status"] == spec["status"], (key, spec["status"], implemented[key]["status"])


def test_authentication_scheme_per_endpoint_matches():
    documented, implemented = doc_endpoints(), route_table()
    for key, spec in documented.items():
        assert implemented[key]["auth"] == spec["auth"], (key, spec["auth"], implemented[key]["auth"])
    device_endpoints = {k for k, v in documented.items() if v["auth"] == "device"}
    assert device_endpoints == {
        ("post", "/api/v1/devices/heartbeat"), ("post", "/api/v1/devices/{device_id}/identify"),
        ("get", "/api/v1/devices/{device_id}/commands/next"),
        ("post", "/api/v1/devices/{device_id}/commands/{command_id}/ack")}


def test_device_credential_header_scheme_is_unchanged():
    source = (BACKEND / "app/api/device_auth.py").read_text(encoding="utf-8")
    assert 'name="Authorization"' in source
    security = (BACKEND / "app/core/security.py").read_text(encoding="utf-8")
    assert 'SCHEME = "Device"' in security and r"Device[ \t]+(\S+)" in security
    assert 'dc_[A-Za-z0-9_-]{43}' in security


def test_request_and_response_fields_match_the_documented_examples():
    cases = [  # (section, block index, class, {json key -> nested class})
        ("2.1", 0, "ProjectOut", {}),
        ("2.2", 0, "DeviceOut", {"declared_fpga": "DeclaredFpga", "reported_fpga": "ReportedFpga"}),
        ("3.3", 0, "UserOut", {}),
        ("3.4", 0, "SystemInfoOut", {"command": "CommandSettingsOut", "supported_hardware": "SupportedHardwareOut"}),
        ("4.1", 0, "ProjectCreate", {}),
        ("4.4", 0, "ProjectUpdate", {}),
        ("4.6", 0, "DeviceCreate", {}),
        ("4.6", 1, "DeviceCreateResponse", {"credential": "CredentialOut"}),
        ("5.1", 0, "HeartbeatRequest", {}),
        ("5.1", 1, "HeartbeatResponse", {}),
        ("5.2", 0, "IdentifyRequest", {}),
        ("5.2", 1, "IdentifyResponse", {}),
        ("5.3", 0, "DeviceStatusOut", {"reported_fpga": "ReportedFpga"}),
        ("5.4", 0, "NextCommandResponse", {"command": "CommandOut"}),
        ("5.5", 0, "AckRequest", {}),
        ("5.5", 1, "AckResponse", {}),
    ]
    for section, index, class_name, nested in cases:
        example = json.loads(json_blocks(section)[index])
        assert set(example) == class_fields(class_name), (section, class_name, set(example) ^ class_fields(class_name))
        for key, nested_class in nested.items():
            value = example[key]
            if isinstance(value, dict) and not any(k.startswith("...") for k in value):
                assert set(value) == class_fields(nested_class), (section, key, nested_class)
    page = json.loads(json_blocks("2.3")[0])
    assert set(page) == class_fields("ProjectPage") == class_fields("DevicePage")
    hardware = json.loads(json_blocks("3.4")[0])["supported_hardware"]
    assert set(hardware["fpga_boards"][0]) == class_fields("FpgaBoardOut")
    assert set(hardware) == class_fields("SupportedHardwareOut")


def test_health_responses_match():
    for key, class_name in (("3.1", "HealthOut"), ("3.2", "ReadyOut")):
        inline = re.search(r"200: `(\{.*?\})`", doc_sections()[key]).group(1)
        assert set(json.loads(inline)) == class_fields(class_name), key


def class_error_table():
    """(code -> status) for every ApiError subclass, resolving inherited status/code."""
    tree = ast.parse((BACKEND / "app/errors.py").read_text(encoding="utf-8"))
    classes = {n.name: n for n in tree.body if isinstance(n, ast.ClassDef)}

    def attr(name, wanted):
        node = classes[name]
        for item in node.body:
            if isinstance(item, ast.Assign) and item.targets[0].id == wanted:
                return item.value.value
        base = node.bases[0].id if node.bases and isinstance(node.bases[0], ast.Name) else None
        return attr(base, wanted) if base in classes else None

    return {name: (attr(name, "status_code"), attr(name, "code")) for name in classes if name != "ApiError"
            if attr(name, "code") is not None}


def test_error_catalogue_matches_the_document():
    documented = {code: int(status) for status, code in re.findall(r"^\| (\d{3}) \| `([a-z_]+)` \|", DOC, re.M)}
    assert len(documented) >= 18
    implemented = {}
    for name, (status, code) in class_error_table().items():
        implemented.setdefault(code, set()).add(status)
    abstract_bases = {"service_unavailable", "conflict"}  # base classes, never raised directly
    for code, statuses in implemented.items():
        if code in abstract_bases:
            continue
        assert code in documented, f"error code {code!r} is implemented but not in the contract"
        assert statuses == {documented[code]}, (code, statuses, documented[code])
    app_source = "\n".join(p.read_text(encoding="utf-8") for p in (BACKEND / "app").rglob("*.py"))
    for code in documented:
        assert f'"{code}"' in app_source, f"documented error code {code!r} does not appear in the code"


def test_error_envelope_shape_is_the_documented_one():
    source = (BACKEND / "app/errors.py").read_text(encoding="utf-8")
    assert '"error": {"code": code, "message": message, "details": details}' in source
    assert '"request_id": request_id' in source
    assert "request_id" in DOC and '"details": null' in DOC


def test_command_defaults_match_the_contract():
    config = (BACKEND / "app/config.py").read_text(encoding="utf-8")
    assert "command_lease_seconds: int = Field(60" in config
    assert "command_max_attempts: int = Field(3" in config
    assert "command_retry_backoff_seconds: int = Field(15" in config
    constants = (BACKEND / "app/constants.py").read_text(encoding="utf-8")
    assert "HEARTBEAT_INTERVAL_SECONDS = 30" in constants and "ONLINE_THRESHOLD_SECONDS = 90" in constants
