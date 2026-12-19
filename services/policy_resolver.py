from datetime import datetime, timezone

from app_config import db

ALLOWED_OPERATORS = {"gt", "gte", "lt", "lte", "eq", "neq", "in"}
ALLOWED_ROUTES = {"NO_ACTION", "REASON", "ALERT", "DIRECT_ALERT"}


def _normalizar_semantica(value: str) -> str:
    return str(value).lower().strip().replace("-", " ").replace("_", " ")


def _normalizar_texto(value):
    if isinstance(value, str):
        return value.lower().strip()
    return value


def _numero(value):
    if isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _comparar(value, operator: str, threshold) -> bool:
    if operator in {"gt", "gte", "lt", "lte"}:
        value_num = _numero(value)
        threshold_num = _numero(threshold)
        if value_num is None or threshold_num is None:
            return False
        if operator == "gt":
            return value_num > threshold_num
        if operator == "gte":
            return value_num >= threshold_num
        if operator == "lt":
            return value_num < threshold_num
        return value_num <= threshold_num

    if operator == "eq":
        return _normalizar_texto(value) == _normalizar_texto(threshold)

    if operator == "neq":
        return _normalizar_texto(value) != _normalizar_texto(threshold)

    if operator == "in":
        if not isinstance(threshold, list):
            return False
        normalized_value = _normalizar_texto(value)
        return normalized_value in {_normalizar_texto(item) for item in threshold}

    return False


def _validar_threshold(operator: str, threshold) -> bool:
    if operator in {"gt", "gte", "lt", "lte"}:
        return _numero(threshold) is not None

    if operator in {"eq", "neq"}:
        return threshold is not None and isinstance(threshold, (str, int, float, bool))

    if operator == "in":
        return isinstance(threshold, list) and bool(threshold)

    return False


def guardar_politica_confiable(policy_id: str, policy: dict) -> dict:
    if not policy_id:
        return {"status": "MISSING_POLICY_ID"}

    semantic_names = policy.get("semantic_names")
    if not isinstance(semantic_names, list) or not semantic_names:
        return {"status": "INVALID_SEMANTIC_NAMES"}

    rules = policy.get("rules")
    if not isinstance(rules, list) or not rules:
        return {"status": "INVALID_RULES"}

    for index, rule in enumerate(rules):
        operator = rule.get("operator")
        if operator not in ALLOWED_OPERATORS:
            return {"status": "INVALID_OPERATOR", "index": index}
        if not _validar_threshold(operator, rule.get("threshold")):
            return {"status": "INVALID_THRESHOLD", "index": index}
        if rule.get("route") not in ALLOWED_ROUTES:
            return {"status": "INVALID_ROUTE", "index": index}

    data = {
        **policy,
        "semantic_names_normalized": [_normalizar_semantica(item) for item in semantic_names],
        "status": "validated",
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }

    db.collection("trusted_policies").document(policy_id).set(data)

    return {"status": "SUCCESS", "policy_id": policy_id}


def buscar_politica_confiable(semantic_name: str, unit: str | None = None) -> dict:
    target = _normalizar_semantica(semantic_name)

    for doc in db.collection("trusted_policies").stream():
        policy = doc.to_dict() or {}
        names = policy.get("semantic_names_normalized", [])
        if target not in names:
            continue

        policy_unit = policy.get("unit")
        if policy_unit is not None and unit is not None and policy_unit != unit:
            continue

        return {"status": "SUCCESS", "policy_id": doc.id, "policy": policy}

    return {"status": "POLICY_NOT_FOUND", "semantic_name": semantic_name, "unit": unit}


def evaluar_consulta_politica(query: dict) -> dict:
    semantic_name = query.get("semantic_name")
    value = query.get("value")
    unit = query.get("unit")

    if value is None:
        return {"status": "MISSING_VALUE"}

    result = buscar_politica_confiable(semantic_name, unit)
    if result.get("status") != "SUCCESS":
        return result

    policy = result["policy"]
    matches = []
    for rule in policy.get("rules", []):
        if _comparar(value, rule["operator"], rule.get("threshold")):
            matches.append(rule)

    if not matches:
        return {
            "status": "SUCCESS",
            "matched": False,
            "policy_id": result["policy_id"],
            "semantic_name": semantic_name,
            "value": value,
            "unit": unit,
            "route": "NO_ACTION",
            "sources": policy.get("sources", []),
        }

    priority = {"NO_ACTION": 0, "REASON": 1, "ALERT": 2, "DIRECT_ALERT": 3}
    selected = max(matches, key=lambda rule: priority[rule["route"]])

    return {
        "status": "SUCCESS",
        "matched": True,
        "policy_id": result["policy_id"],
        "semantic_name": semantic_name,
        "value": value,
        "unit": unit,
        "classification": selected.get("classification"),
        "route": selected["route"],
        "message_hint": selected.get("message_hint"),
        "source_basis": selected.get("source_basis"),
        "sources": policy.get("sources", []),
    }


def resolver_consultas_politica(queries: list[dict]) -> dict:
    if not isinstance(queries, list):
        return {"status": "INVALID_QUERIES"}

    results = [evaluar_consulta_politica(query) for query in queries]

    return {"status": "SUCCESS", "query_count": len(queries), "results": results}
