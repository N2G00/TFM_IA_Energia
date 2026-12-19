"""
Context for electricity-bill feedback: the household profile (so an
LLM can judge whether a bill is proportionate to who lives there) plus
recent prior bills (so it can compare against the household's own
history, which is far more grounded than a generic benchmark).

Bills that are exact content duplicates (same provider/period/kWh/
total) are collapsed to one - the Electricity Bill Monitor workflow
has re-processed the same test PDF several times during development,
and without this a "your consumption changed" comparison would be
comparing the same bill against copies of itself.
"""

from app_config import db
from services.household import obtener_perfil_hogar

BILLS_COLLECTION = "facturas_electricas"


def _bill_signature(data: dict):
    period = data.get("billing_period") or {}
    return (
        data.get("provider"),
        str(period.get("start")),
        str(period.get("end")),
        data.get("consumption_kwh"),
        data.get("total_amount_eur"),
    )


def _serializable_period(period):
    if not isinstance(period, dict):
        return period
    return {
        "start": str(period.get("start")) if period.get("start") else None,
        "end": str(period.get("end")) if period.get("end") else None,
    }


def guardar_factura(chat_id: str, document_id: str, **campos) -> dict:
    if not chat_id:
        return {"status": "MISSING_CHAT_ID"}
    if not document_id:
        return {"status": "MISSING_DOCUMENT_ID"}

    campos = {k: v for k, v in campos.items() if v is not None}
    db.collection("usuarios").document(str(chat_id)).collection(BILLS_COLLECTION).document(str(document_id)).set(campos, merge=True)

    return {"status": "SUCCESS", "document_id": document_id}


def obtener_contexto_factura(chat_id: str, exclude_document_id: str | None = None, limit: int = 5) -> dict:
    if not chat_id:
        return {"status": "MISSING_CHAT_ID"}

    perfil = obtener_perfil_hogar(chat_id)
    household_profile = perfil.get("household_profile", {}) if perfil.get("status") == "SUCCESS" else {}

    query = (
        db.collection("usuarios")
        .document(str(chat_id))
        .collection(BILLS_COLLECTION)
        .order_by("processed_at", direction="DESCENDING")
        .limit(50)
    )

    seen_signatures = set()
    bills = []
    for doc in query.stream():
        if exclude_document_id and doc.id == exclude_document_id:
            continue
        data = doc.to_dict() or {}
        signature = _bill_signature(data)
        if signature in seen_signatures:
            continue
        seen_signatures.add(signature)

        bills.append({
            "document_id": doc.id,
            "provider": data.get("provider"),
            "billing_period": _serializable_period(data.get("billing_period")),
            "consumption_kwh": data.get("consumption_kwh"),
            "total_amount_eur": data.get("total_amount_eur"),
            "contracted_power_kw": data.get("contracted_power_kw"),
            "processed_at": str(data.get("processed_at")),
        })

        if len(bills) >= limit:
            break

    return {
        "status": "SUCCESS",
        "household_profile": household_profile,
        "recent_bills": bills,
    }
