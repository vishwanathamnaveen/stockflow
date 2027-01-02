"""Build the service graph: services, APIs, topics and how they connect.

    python tools/context/service_graph.py            # writes graphs/service-graph.json + graphs/SERVICE_GRAPH.md

Sources (each edge records which ones confirm it):
  config    config/services.yaml, config/subscriptions.yaml (optional), gateway routes.py (optional)
  contract  contracts/openapi/<service>.json|yaml, contracts/events.yaml
  static    the service's code, read through its convention presets (tools/context/conventions.py): REST clients
            (ServiceClient, Feign, RestTemplate / WebClient, HttpClient, axios, ...), event publication
            (publish_event, KafkaTemplate / RabbitTemplate / StreamBridge, emit, ...) and event handlers
            (HANDLERS dict, @KafkaListener / @RabbitListener / @JmsListener, @EventPattern, ...)
  service   product client references paired with endpoint keys, or observed CLIENT peers
  runtime   var/traces/<service>.jsonl (CLIENT spans with peer.service, CONSUMER spans)

Consistency checks between these sources are written to `checks`; the context
manifest surfaces the ones that touch a task as conflicts.

Freshness: `inputs_digest` hashes the config, contract and service source files above, plus the context-engine
version (a kit upgrade that finds new edges rebuilds the graph once). Traces are excluded on
purpose: runtime evidence proves presence only, so new traffic is picked up on the next refresh but never makes the
graph "stale".
"""
from __future__ import annotations

import ast
import json
import re
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import mybatis  # noqa: E402
from common import (CONTEXT_ENGINE_VERSION, GRAPHS, ROOT, TRACES, brownfield_config, data_digest, files_digest, handler_topics, head_commit, load_json,  # noqa: E402
                    generated_source, is_test_path, load_openapi, load_yaml, openapi_file, openapi_path_regex, package_dir, publishers, registry,
                    rel, rest_calls, service_dir, service_excludes, source_files, source_state, symbol_index,
                    split_words, write_atomic)

HTTP_METHODS = {"get", "post", "put", "patch", "delete"}
DEFAULT_OPS_PATHS = ["/health"]


def ops_paths() -> set[str]:
    """Operational endpoints left out of the API list (brownfield.service_graph.ops_paths)."""
    return set((brownfield_config().get("service_graph") or {}).get("ops_paths") or DEFAULT_OPS_PATHS)


def code_apis(service: str) -> list[dict]:
    """APIs of a service without an OpenAPI contract: the HTTP routes its code declares (convention presets), with
    request / response types from the route signatures. Marked source: code, so a reader knows no contract backs
    them (contract-shape checks are weaker than with a real OpenAPI file)."""
    import conventions
    index = symbol_index(service)
    apis, seen = [], {}
    registrations = getattr(index, "registered_routes", {})

    def declared():
        for sym in index.product_symbols():
            rows = registrations.get(sym.key, [])
            if sym.route and not any(row[0] == sym.route for row in rows):
                yield sym, sym.route, {}
            for route, site, wrapped in rows:
                yield sym, route, {"registration": site, "wrapped": wrapped}

    for sym, route, extra in declared():
        if not route:
            continue
        method, path = route
        api_id = f"{service}:{method} {path}"
        if path in ops_paths():
            continue
        if api_id in seen:
            existing = seen[api_id]
            if (existing["location"] != f"{sym.file}:{sym.start}" and
                    (extra or existing.get("registration"))):
                existing["ambiguous_registration"] = True
            continue
        header = "\n".join(index.texts.get(sym.file, "").splitlines()[sym.start - 1:sym.end])
        apis.append({"id": api_id, "service": service, "method": method, "path": path, "operation_id": sym.qualname,
                     "summary": (sym.docstring.strip().splitlines() or [""])[0][:120],
                     "request_schema": conventions.request_type(header, index.conventions, ROOT),
                     "response_schema": conventions.response_type(sym.signature, sym.name),
                     **extra, "source": "code", "location": f"{sym.file}:{sym.start}"})
        seen[api_id] = apis[-1]
    return apis


def _apis() -> list[dict]:
    apis = []
    skip = ops_paths()
    for service in registry():
        path = openapi_file(service)
        if path is None:
            apis += code_apis(service)
            continue
        for api_path, ops in (load_openapi(path).get("paths") or {}).items():
            for method, op in ops.items():
                if method not in HTTP_METHODS or api_path in skip or not isinstance(op, dict):
                    continue
                apis.append({
                    "id": f"{service}:{method.upper()} {api_path}", "service": service, "method": method.upper(),
                    "path": api_path, "operation_id": op.get("operationId"), "summary": op.get("summary", ""),
                    "request_schema": _schema_ref(op.get("requestBody", {})),
                    "response_schema": _schema_ref(op.get("responses", {}).get(next(iter(op.get("responses", {"": 0})), ""), {})),
                })
    return apis


def _schema_ref(block: dict) -> str | None:
    text = json.dumps(block)
    m = re.search(r'#/components/schemas/([A-Za-z0-9_]+)', text)
    return m.group(1) if m else None


def load_event_catalogue() -> tuple[dict, list[dict]]:
    """contracts/events.yaml topics; tolerates `type?` optional markers that strict YAML rejects."""
    path = ROOT / "contracts" / "events.yaml"
    if not path.exists():
        return {}, []
    text = path.read_text(encoding="utf-8", errors="replace")
    try:
        return (yaml.safe_load(text) or {}).get("topics", {}) or {}, []
    except yaml.YAMLError as exc:
        lenient = re.sub(r"(?<=:)(\s*)([A-Za-z_\[\]]+\?)(?=\s*[,}\]])", lambda m: f'{m.group(1)}"{m.group(2)}"', text)
        check = {"severity": "warning", "kind": "event_catalogue_not_strict_yaml", "topics": [],
                 "message": f"contracts/events.yaml is not valid YAML ({str(exc).splitlines()[0]}); "
                            "optional markers like `str?` inside {...} must be quoted",
                 "evidence": rel(path)}
        return (yaml.safe_load(lenient) or {}).get("topics", {}) or {}, [check]


def match_api(apis: list[dict], service: str, method: str, path: str) -> dict | None:
    """The contract operation a call / route stands for. Method ANY (net/http HandleFunc, RestTemplate.exchange)
    matches any method of the path."""
    candidates = [a for a in apis if a["service"] == service and (method == "ANY" or a["method"] == method)]
    exact = [a for a in candidates if a["path"] == path]
    if exact:
        return exact[0]
    for api in sorted(candidates, key=lambda a: a["path"].count("{")):
        if openapi_path_regex(api["path"]).match(path):
            return api
    return None


def compatible_constraints(template: str, parts: list[str]) -> bool:
    """Allow known numeric Spring constraints. Never execute regexes from a repository."""
    for expected, actual in zip(template.strip("/").split("/"), parts):
        if expected.startswith("{") and ":" in expected and actual != "{p}":
            constraint = expected.split(":", 1)[1].rstrip("}")
            if constraint not in (r"[0-9]+", r"\d+", r"\\d+") or not re.fullmatch("[0-9]+", actual):
                return False
    return True


def match_relative(apis: list[dict], method: str, path: str) -> list[dict]:
    """The routes a relative URL (browser fetch, axios, HttpClient) can stand for, any service. Parameters written as
    ${id}, {id}, :id or %s match any path parameter; the path is tried as written, then without one or two leading
    segments (a gateway or base-URL prefix such as /api or /api/v1). The most specific routes win (fewest
    parameters): one route is a link, several are ambiguous and the caller reports them."""
    path = re.sub(r"\$\{[^}]*\}|\{[^}]*\}|(?<=/):\w+|%[sdu]", "{p}", path.split("?")[0].split("#")[0]).rstrip("/")
    parts = [p for p in path.split("/") if p]
    for drop in range(min(3, len(parts))):
        if drop and not re.fullmatch(r"api|v[0-9]+|gateway|{p}", parts[drop-1], re.I):
            break  # stripping arbitrary resource names can link to an unrelated endpoint
        rest = parts[drop:]
        if not any(p != "{p}" for p in rest):
            break                                        # nothing literal left to match on
        candidate = "/" + "/".join(rest)
        hits = [a for a in apis if (method == "ANY" or a["method"] == method)
                and openapi_path_regex(a["path"].rstrip("/") or "/").match(candidate)
                and compatible_constraints(a["path"], rest)]
        if hits:
            fewest = min(a["path"].count("{") for a in hits)
            return [a for a in hits if a["path"].count("{") == fewest]
    return []


def _rest_calls(service: str) -> list[dict]:
    return rest_calls(service)


def _publishers(service: str) -> list[dict]:
    return publishers(service)


def _gateway_routes() -> dict[str, str]:
    """ROUTES of an API gateway service named "gateway" (Python routes.py), when the repo has one."""
    if "gateway" not in registry() or not (package_dir("gateway") / "routes.py").exists():
        return {}
    path = package_dir("gateway") / "routes.py"
    tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
    for node in tree.body:
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            target = node.targets[0] if isinstance(node, ast.Assign) else node.target
            if getattr(target, "id", None) == "ROUTES":
                return ast.literal_eval(node.value)
    return {}


def _peer_names(services):
    """Resolve normalized identities only when every claimant is the same target."""
    claims = defaultdict(set)
    for name, cfg in services.items():
        path = Path(str(cfg.get("path") or "").replace("\\", "/"))
        aliases = cfg.get("aliases") or []
        if isinstance(aliases, str):
            aliases = [aliases]
        for value in (name, cfg.get("deployment"), path.name, path.parent.name, *aliases):
            if isinstance(value, str) and value:
                key = "".join(split_words(value))
                if key:
                    claims[key].add(name)
    return {key: next(iter(owners)) for key, owners in claims.items() if len(owners) == 1}


_ENDPOINT_ROLES = ("addr", "address", "endpoint", "host", "url", "uri")
_CLIENT_ROLES = ("client", "proxy", "stub")


def _peer_refs(values, roles, names):
    """Only match whole normalized names, not substrings like 'pay' in 'prepay'."""
    for value in sorted(v for v in values if v.lower().endswith(roles)):
        if not re.fullmatch(r"[\w.-]+", value):
            continue
        parts = split_words(value)
        if len(parts) < 2 or parts[-1] not in roles:
            continue
        claims = {names.get("".join(parts[:-1]))}
        if roles == _CLIENT_ROLES and parts[0] in {"new", "create", "make", "build", "get"}:
            claims.add(names.get("".join(parts[1:-1])))
        claims.discard(None)
        if len(claims) == 1:
            yield claims.pop(), value


def _client_sites(index, names):
    """Pair two independent signals from product symbols. Never infer a peer from a name alone.

    The endpoint can be bound during startup in a different file from the client.
    Retain the originating key and call site for review, never a configuration value.
    """
    endpoints, clients, lines = {}, {}, {}
    excluded = {p for p, text in index.texts.items() if generated_source(text)}

    def location(sym, pattern):
        if sym.file not in lines:
            lines[sym.file] = index.texts[sym.file].splitlines()
        for i in range(sym.start - 1, min(sym.end, len(lines[sym.file]))):
            if pattern.search(lines[sym.file][i]):
                return f"{sym.file}:{i + 1}"

    for sym in index.product_symbols():
        if sym.file in excluded:
            continue
        for peer, key in _peer_refs(sym.strings, _ENDPOINT_ROLES, names):
            if peer != index.service and peer not in endpoints:
                site = location(sym, re.compile(r"\b" + re.escape(key) + r"\b"))
                if site:
                    endpoints[peer] = {"key": key, "location": site}
        for peer, ref in _peer_refs(sym.refs, _CLIENT_ROLES, names):
            if peer != index.service and peer not in clients:
                site = location(sym, re.compile(r"\b" + re.escape(ref) + r"\s*(?:\.\s*\w+\s*)?\("))
                if site:
                    clients[peer] = {"client": ref, "location": site}
    return {peer: {**clients[peer], "endpoint": endpoints[peer]} for peer in clients.keys() & endpoints.keys()}


def _service_calls(services, edges, peers):
    """Service-level evidence never asserts an API, transport, operation or permission to edit."""
    names = _peer_names(services)
    known = {(e["source"], e["target"]) for e in edges if e["type"] in {"rest", "gateway_route"}}
    found = {}
    for service in services:
        for peer, site in _client_sites(symbol_index(service), names).items():
            if (service, peer) not in known:
                found[service, peer] = {"evidence": ["static", "endpoint_reference"],
                                        "resolution": "inferred", **site}
    for (caller, peer), observed in peers.items():
        target = names.get("".join(split_words(peer)))
        if caller not in services or not target or caller == target or (caller, target) in known:
            continue
        entry = found.setdefault((caller, target), {"evidence": []})
        if "runtime" not in entry["evidence"]:
            entry["evidence"].append("runtime")
        entry["resolution"] = "observed"
        runtime = entry.setdefault("runtime", {"calls": 0, "sample_trace": observed["sample_trace"]})
        runtime["calls"] += observed["calls"]
    return [{"type": "service_call", "source": caller, "target": peer, **row}
            for (caller, peer), row in sorted(found.items())]


def _runtime(apis: list[dict]) -> tuple[Counter, dict, Counter, list[dict], dict]:
    """Read trace files once, retaining client peers even without an HTTP contract."""
    rest, samples, consumed, unmatched, peers = Counter(), {}, Counter(), [], {}
    if not TRACES.exists():
        return rest, samples, consumed, unmatched, peers
    ports = {cfg["port"]: name for name, cfg in registry().items() if cfg.get("port")}
    for trace in TRACES.glob("*.jsonl"):
        for line in trace.open(encoding="utf-8"):
            try:
                span = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(span, dict) or not isinstance(span.get("attributes", {}), dict):
                continue
            attrs, caller = span.get("attributes", {}), span.get("service")
            if span.get("kind") == "CLIENT" and isinstance(caller, str) and isinstance(attrs.get("peer.service"), str):
                row = peers.setdefault((caller, attrs["peer.service"]), {"calls": 0, "sample_trace": span.get("trace_id")})
                row["calls"] += 1
            if span.get("kind") == "CLIENT" and attrs.get("http.url"):
                url = urlparse(attrs["http.url"])
                target = attrs.get("peer.service") or ports.get(url.port)
                if not target or target == "event-bus" or caller == "gateway":
                    continue   # bus deliveries and gateway proxying are modelled as edges of their own
                api = match_api(apis, target, attrs.get("http.method", span.get("name", "")).upper(), url.path)
                if api:
                    rest[(caller, api["id"])] += 1
                    samples.setdefault((caller, api["id"]), span["trace_id"])
                elif not url.path.startswith("/events"):
                    unmatched.append({"caller": caller, "target": target, "path": url.path})
            elif span.get("kind") == "CONSUMER" and span.get("name", "").endswith(" process"):
                topic = span["name"].rsplit(" ", 1)[0]
                consumed[(topic, caller)] += 1
                samples.setdefault((topic, caller), span["trace_id"])
    return rest, samples, consumed, unmatched, peers


def input_files(mappers=None) -> list[Path]:
    files = [ROOT / ".claude" / "config.yaml", ROOT / "config" / "services.yaml", ROOT / "config" / "subscriptions.yaml", ROOT / "contracts" / "events.yaml",
             ROOT / "config" / "conventions.yaml"]
    files += sorted(p for suffix in ("json", "yaml", "yml") for p in (ROOT / "contracts" / "openapi").glob(f"*.{suffix}"))
    files += [ROOT / (registry()[s].get("openapi")) for s in registry() if registry()[s].get("openapi")]
    for service in registry():
        files.extend(sorted(p for p in service_dir(service).glob("*.config.*") if p.is_file()))
        for path in source_files(service_dir(service), exclude=service_excludes(service), extra_suffixes=(".xml",)):
            if path.suffix.lower() == ".xml":
                if is_test_path(rel(path)) or not path.name.lower().endswith("mapper.xml"):
                    continue
                if mappers is not None:
                    mappers[service].append(path)
            files.append(path)
    return list(dict.fromkeys(files))


def inputs_digest(mappers=None) -> str:
    return data_digest({"files": files_digest(input_files(mappers)), "engine": CONTEXT_ENGINE_VERSION,
                        "inventory": 1, "clients": 3, "mybatis": 2})


def registry_changes(graph=None):
    """Compare only the registry fields already recorded in the previous service graph."""
    if graph is None:
        path = GRAPHS / "service-graph.json"
        if not path.exists():
            return {}
        try:
            graph = load_json(path)
        except (ValueError, OSError):
            return {"baseline": "unreadable"}
    if not isinstance(graph, dict) or not isinstance(graph.get("services"), dict):
        return {"baseline": "unavailable"}
    before = graph["services"]
    if any(not isinstance(row, dict) for row in before.values()):
        return {"baseline": "unreadable"}
    current = registry()
    common = sorted(before.keys() & current.keys())
    changes = {"added": sorted(current.keys() - before.keys()), "removed": sorted(before.keys() - current.keys())}
    for key in ("owner", "description"):
        changes[key] = [name for name in common if before[name].get(key) != current[name].get(key)]
    return {key: names for key, names in changes.items() if names}


def freshness() -> dict:
    path = GRAPHS / "service-graph.json"
    if not path.exists():
        return {"state": "missing"}
    graph = load_json(path)
    recorded = graph.get("inputs_digest")
    state = "fresh" if recorded == inputs_digest() else "stale"
    out = {"state": state, "built_at_commit": graph.get("built_at_commit")}
    if state == "stale" and (changes := registry_changes(graph)):
        out["registry_changes"] = changes
    if recorded is None:
        out["reason"] = "built before input digests were recorded; rebuild"
    return out


def build() -> dict:
    services = registry()
    mappers = defaultdict(list)
    digest = inputs_digest(mappers)   # taken before reading: an edit during the build leaves the graph stale, not wrong-fresh
    apis = _apis()
    events, catalogue_checks = load_event_catalogue()
    sub_path = ROOT / "config" / "subscriptions.yaml"
    subscriptions = (load_yaml(sub_path).get("subscriptions") or {}) if sub_path.exists() else {}
    # Routing is declared in config only in repos with a broker-routing file; elsewhere (Kafka, RabbitMQ, SQS
    # listeners) the handler annotation *is* the subscription, so "not routed" checks would only be noise.
    routing_declared = bool(subscriptions)
    runtime_rest, samples, runtime_consumed, runtime_unmatched, peers = _runtime(apis)
    edges, checks = [], list(catalogue_checks)
    for api in apis:
        if api.get("ambiguous_registration"):
            checks.append(dict(kind="route_registration_unresolved", severity="info", services=[api["service"]],
                               message=f"Multiple handlers declare {api['id']}",
                               evidence=api.get("registration") or api["location"]))
    for svc in services:
        checks.extend(getattr(symbol_index(svc), "registration_checks", ()))
    statements = []
    for service, paths in mappers.items():
        rows, issues = mybatis.collect(service, paths, symbol_index(service), rel)
        statements.extend(rows)
        checks.extend(issues)

    for prefix, target in _gateway_routes().items():
        edges.append({"type": "gateway_route", "source": "gateway", "target": target,
                      "prefix": f"/api/{prefix}", "evidence": ["config"]})

    static_rest = set()
    for service in services:
        for call in _rest_calls(service):
            if call["target"] is None:                   # relative URL: UI -> API by path
                hits = [] if call.get("unresolved") else match_relative(apis, call["method"], call["path"])
                if len(hits) == 1 and hits[0].get("ambiguous_registration"):
                    call = {**call, "unresolved": "multiple handlers declare this route"}
                if len(hits) != 1 or call.get("unresolved"):
                    checks.append({"severity": "info", "kind": "ui_call_unresolved", "services": [service],
                                   "client": call["client"], "candidates": [a["id"] for a in hits],
                                   "message": f"{service} {call['client']} calls {call['method']} {call['path']}: "
                                              + (call.get("unresolved", "matches no known route") if not hits else "matches several routes: "
                                                 + ", ".join(a["id"] for a in hits[:5])),
                                   "evidence": f"{call['file']}:{call['line']}"})
                    continue
                api = hits[0]
                edge = {"type": "rest" if api["service"] != service else "calls_api", "source": service,
                        "target": api["service"], "api": api["id"], "client": call["client"],
                        "evidence": ["static", "path"], "location": f"{call['file']}:{call['line']}"}
                if call.get("base_source"):
                    edge["base_source"] = call["base_source"]
                if edge["type"] == "rest":
                    static_rest.add((service, api["id"]))
                edges.append(edge)
                continue
            api = match_api(apis, call["target"], call["method"], call["path"])
            if api is None:
                checks.append({"severity": "error", "kind": "client_path_not_in_contract", "services": [service, call["target"]],
                               "message": f"{service} {call['client']} calls {call['method']} {call['path']} on {call['target']}, "
                                          f"not in {rel(openapi_file(call['target'])) if openapi_file(call['target']) else 'its OpenAPI contract (none found)'}",
                               "evidence": f"{call['file']}:{call['line']}"})
                continue
            key = (service, api["id"])
            static_rest.add(key)
            edge = {"type": "rest", "source": service, "target": call["target"], "api": api["id"],
                    "client": call["client"], "evidence": ["static", "contract"], "location": f"{call['file']}:{call['line']}"}
            if runtime_rest.get(key):
                edge["evidence"].append("runtime")
                edge["runtime"] = {"calls": runtime_rest[key], "sample_trace": samples[key]}
            edges.append(edge)
    for (caller, api_id), count in runtime_rest.items():
        if (caller, api_id) not in static_rest:
            checks.append({"severity": "warning", "kind": "runtime_call_without_static_client", "services": [caller, api_id.split(":")[0]],
                           "message": f"runtime shows {caller} calling {api_id} ({count}x) but no client code was found",
                           "evidence": samples[(caller, api_id)]})
    for item in runtime_unmatched[:10]:
        checks.append({"severity": "warning", "kind": "runtime_call_not_in_contract", "services": [item["caller"], item["target"]],
                       "message": f"runtime call {item['caller']} -> {item['target']} {item['path']} matches no OpenAPI path"})

    code_publishers: dict[str, list[dict]] = defaultdict(list)
    for service in services:
        for pub in _publishers(service):
            code_publishers[pub["topic"]].append({**pub, "service": service})
    handlers = {service: handler_topics(service) for service in services}

    for topic in sorted(set(events) | set(code_publishers) | set(subscriptions)):
        declared = events.get(topic, {})
        for pub in code_publishers.get(topic, []):
            evidence = ["static"] + (["contract"] if declared.get("producer") == pub["service"] else [])
            edges.append({"type": "publishes", "source": pub["service"], "target": f"topic:{topic}",
                          "symbol": pub["symbol"], "evidence": evidence, "location": f"{pub['file']}:{pub['line']}"})
            if declared and declared.get("producer") != pub["service"]:
                checks.append({"severity": "warning", "kind": "producer_mismatch", "topics": [topic], "services": [pub["service"]],
                               "message": f"{topic}: code publishes from {pub['service']}, events.yaml says {declared.get('producer')}"})
        if topic not in events:
            checks.append({"severity": "warning", "kind": "topic_not_in_catalogue", "topics": [topic],
                           "message": f"{topic} is published/subscribed but missing from contracts/events.yaml"})
        if declared and not code_publishers.get(topic):
            checks.append({"severity": "info", "kind": "declared_topic_never_published", "topics": [topic],
                           "message": f"{topic} is in events.yaml (producer {declared.get('producer')}) but no publishing code was found"})
        routed = set(subscriptions.get(topic, []))
        declared_consumers = set(declared.get("consumers", []))
        for service in sorted(routed | declared_consumers | {s for s, h in handlers.items() if topic in h}):
            evidence = []
            if service in routed:
                evidence.append("config")
            if service in declared_consumers:
                evidence.append("contract")
            if topic in handlers.get(service, {}):
                evidence.append("static")
            edge = {"type": "consumes", "source": f"topic:{topic}", "target": service,
                    "handler": handlers.get(service, {}).get(topic), "evidence": evidence}
            if runtime_consumed.get((topic, service)):
                edge["evidence"].append("runtime")
                edge["runtime"] = {"deliveries": runtime_consumed[(topic, service)], "sample_trace": samples[(topic, service)]}
            edges.append(edge)
            if service in routed and topic not in handlers.get(service, {}):
                checks.append({"severity": "error", "kind": "subscription_without_handler", "topics": [topic], "services": [service],
                               "message": f"{topic} is routed to {service} but {service} has no handler for it (deliveries will fail)"})
            if routing_declared and topic in handlers.get(service, {}) and service not in routed:
                checks.append({"severity": "warning", "kind": "handler_without_subscription", "topics": [topic], "services": [service],
                               "message": f"{service} handles {topic} but config/subscriptions.yaml does not route it there"})
            if service in routed and service not in declared_consumers:
                checks.append({"severity": "warning", "kind": "consumer_not_in_catalogue", "topics": [topic], "services": [service],
                               "message": f"{topic} is routed to {service} but events.yaml does not list it as a consumer"})
            if routing_declared and service in declared_consumers and service not in routed:
                checks.append({"severity": "warning", "kind": "catalogue_consumer_not_routed", "topics": [topic], "services": [service],
                               "message": f"events.yaml lists {service} as a consumer of {topic} but it is not subscribed"})
        if code_publishers.get(topic) and not routed and (routing_declared or not any(topic in h for h in handlers.values())):
            checks.append({"severity": "info", "kind": "topic_without_subscribers", "topics": [topic],
                           "message": f"{topic} is published but has no subscribers"})

    edges.extend(_service_calls(services, edges, peers))
    depends: dict[tuple[str, str], set[str]] = defaultdict(set)
    for edge in edges:
        if edge["type"] in {"rest", "service_call"}:
            depends[(edge["source"], edge["target"])].add(edge["type"])
    for edge in (e for e in edges if e["type"] == "publishes"):
        for consumer in (e for e in edges if e["type"] == "consumes" and e["source"] == edge["target"]):
            depends[(consumer["target"], edge["source"])].add(f"event:{edge['target'][6:]}")

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "built_at_commit": head_commit(), **source_state(), "inputs_digest": digest,
        "services": {name: {"port": cfg.get("port"), "package": cfg.get("package"), "owner": cfg.get("owner"),
                            "description": cfg.get("description"),
                            "kind": cfg.get("kind", "unclassified"), "module_group": cfg.get("module_group"),
                            "deployment": cfg.get("deployment"),
                            "database": cfg.get("database"),
                            "path": rel(service_dir(name)), "languages": sorted(symbol_index(name).languages),
                            "conventions": symbol_index(name).conventions}
                     for name, cfg in services.items()},
        "apis": apis,
        "topics": {name: {"producer": t.get("producer"), "consumers": t.get("consumers", []), "payload": t.get("payload")}
                   for name, t in events.items()},
        "edges": edges,
        "dependencies": [{"consumer": c, "provider": p, "channels": sorted(ch)} for (c, p), ch in sorted(depends.items())],
        "mapper_statements": statements,
        "checks": checks,
    }


def inventory_summary(graph: dict) -> str:
    rows = graph["services"]
    deployments = {row["deployment"] for row in rows.values() if row.get("deployment")}
    labels = "no deployment IDs declared"
    if deployments:
        labels = f"{len(deployments)} declared deployment" + ("s" if len(deployments) != 1 else "")
    return f"{len(rows)} analysis target" + ("s" if len(rows) != 1 else "") + f", {labels}"


def render_markdown(graph: dict) -> str:
    lines = ["# Service graph", "", f"Generated {graph['generated_at']} at commit `{graph['built_at_commit']}` by "
             "`tools/context/service_graph.py`. Service calls are labeled by evidence. Dotted lines show events.", "",
             inventory_summary(graph), "", "```mermaid", "flowchart LR"]
    for edge in graph["edges"]:
        if edge["type"] == "rest":
            lines.append(f"  {edge['source']} -->|{edge['api'].split(':', 1)[1]}| {edge['target']}")
        elif edge["type"] == "service_call":
            lines.append(f"  {edge['source']} -->|{edge['resolution']}| {edge['target']}")
    for dep in graph["dependencies"]:
        for channel in dep["channels"]:
            if channel.startswith("event:"):
                lines.append(f"  {dep['provider']} -.->|{channel[6:]}| {dep['consumer']}")
    lines += ["```", "", "## Service dependencies", "", "| Consumer | Provider | Channels |", "|---|---|---|"]
    lines += [f"| {d['consumer']} | {d['provider']} | {', '.join(d['channels'])} |" for d in graph["dependencies"]]
    calls = [e for e in graph["edges"] if e["type"] == "service_call"]
    if calls:
        lines += ["", "## Service calls to review", "",
                  "A service relationship does not establish which operation a story affects.", "",
                  "| Caller | Peer | Resolution | Client site | Endpoint key | Observations |", "|---|---|---|---|---|---|"]
        for e in calls:
            lines.append(f"| {e['source']} | {e['target']} | {e['resolution']} | `{e.get('location', '—')}` | "
                         f"`{e.get('endpoint', {}).get('key', '—')}` | {e.get('runtime', {}).get('calls', 0)} |")
    lines += ["", "## REST edges", "", "| Caller | Client | API | Evidence | Runtime calls |", "|---|---|---|---|---|"]
    for e in (e for e in graph["edges"] if e["type"] == "rest"):
        lines.append(f"| {e['source']} | `{e['client']}` | `{e['api']}` | {', '.join(e['evidence'])} | "
                     f"{e.get('runtime', {}).get('calls', 0)} |")
    lines += ["", "## Events", "", "| Topic | Publisher (symbol) | Consumer (handler) | Evidence |", "|---|---|---|---|"]
    for e in (e for e in graph["edges"] if e["type"] == "consumes"):
        pubs = [p for p in graph["edges"] if p["type"] == "publishes" and p["target"] == e["source"]]
        pub = ", ".join(f"{p['source']} (`{p['symbol']}`)" for p in pubs) or "—"
        lines.append(f"| `{e['source'][6:]}` | {pub} | {e['target']} (`{e.get('handler')}`) | {', '.join(e['evidence'])} |")
    for p in (p for p in graph["edges"] if p["type"] == "publishes"):
        if not any(e["type"] == "consumes" and e["source"] == p["target"] for e in graph["edges"]):
            lines.append(f"| `{p['target'][6:]}` | {p['source']} (`{p['symbol']}`) | — | {', '.join(p['evidence'])} |")
    lines += ["", "## Consistency checks", ""]
    lines += [f"- **{c['severity']}** `{c['kind']}` — {c['message']}" for c in graph["checks"]] or ["- none"]
    return "\n".join(lines) + "\n"


def main() -> int:
    graph = build()
    write_atomic(GRAPHS / "service-graph.json", json.dumps(graph, separators=(",", ":")))
    write_atomic(GRAPHS / "SERVICE_GRAPH.md", render_markdown(graph))
    counts = Counter(e["type"] for e in graph["edges"])
    print(f"service graph: {inventory_summary(graph)}, {len(graph['apis'])} APIs, {len(graph['topics'])} topics, "
          f"edges {dict(counts)}, {len(graph['checks'])} checks -> {rel(GRAPHS)}/")
    return 0


if __name__ == "__main__":
    sys.exit(main())
