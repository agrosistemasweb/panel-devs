"""Genera semanal.json para el tablero de la weekly: sólo números e IDs de tickets, nunca títulos.

Los tres totales salen de data.json, para que el tablero y el panel de devs digan siempre lo mismo.
"""

import json
import os
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from generar_datos import ARGENTINA, EQUIPOS, ESTADOS_DEV, ESTADOS_PROMOCION, ESTADOS_QA, ESTADOS_REVISION, es_madre, modulo, post

# Ocho días con hoy incluido: de una weekly a la siguiente (viernes a viernes).
DIAS = 8
# Los resúmenes de devueltos y de los que ya habían vuelto miran los últimos días, con hoy incluido.
DIAS_RESUMEN = 3
# Antes de esta fecha los estados se pasaban de ClickUp en tandas: no miden trabajo de ese día.
INICIO_LINEAR = "2026-12-14"
# Aprobar y devolver cuenta sólo si lo movió QA; lo demás es reordenar estados.
PERSONAS_QA = {"laura.mignanelli", "capacitacion", "famacartin", "matiasmartin766"}
ARREGLADO = ESTADOS_REVISION | ESTADOS_PROMOCION | set(ESTADOS_QA)

OBJETIVOS = [
    {"nombre": "Conciliación bancaria automática", "madre": "AS-316"},
    {"nombre": "Carga de comprobantes automática", "madre": "AS-254"},
    {"nombre": "Migración Aplicación web", "madre": "AS-545"},
]
# Decisiones y notas de la revisión del diseño: no son trabajo a seguir.
ETIQUETAS_NOTA = {"lámina", "decisión"}
# Con la PR subida el trabajo está hecho: de In Review en adelante cuenta como hecho.
ETAPAS = {
    "backlog": "por_hacer", "todo": "por_hacer", "blocked": "por_hacer",
    "in progress": "en_curso",
    "in review": "hecho", "in development": "hecho", "ready for qa": "hecho", "in qa": "hecho", "done": "hecho",
}

Q_MOVIMIENTOS = """
query($equipos: [String!], $desde: DateTimeOrDuration!, $despues: String) {
  issues(first: 50, after: $despues, includeArchived: true, filter: {
    team: { key: { in: $equipos } }, updatedAt: { gte: $desde }
  }) {
    pageInfo { hasNextPage endCursor }
    nodes {
      identifier
      project { name }
      team { key }
      labels { nodes { name parent { name } } }
      children(first: 1) { nodes { id } }
      history(first: 50) { nodes { createdAt actor { displayName } fromState { name } toState { name } } }
    }
  }
}"""

Q_HIJOS = """
query($id: String!) {
  issue(id: $id) { children(first: 100, includeArchived: true) { nodes { identifier state { name } labels { nodes { name } } } } }
}"""


def movimientos(clave, desde):
    despues = None
    while True:
        d = post("https://api.linear.app/graphql", clave, Q_MOVIMIENTOS,
                 {"equipos": EQUIPOS, "desde": f"{desde}T00:00:00-03:00", "despues": despues})["issues"]
        yield from d["nodes"]
        if not d["pageInfo"]["hasNextPage"]:
            return
        despues = d["pageInfo"]["endCursor"]


def series(issues):
    """Por día, los tickets que cambiaron de estado. Un ticket cuenta una vez por día en cada serie.

    Reabierto: un arreglado que QA ya había devuelto antes.
    Devuelto por error: si QA lo pasa a Done desde un estado de dev sin que vuelva a pasar por QA,
    la devolución anterior no cuenta.
    """
    dias = {s: defaultdict(set) for s in ("arreglados", "reabiertos", "aprobados", "devueltos")}
    for i in issues:
        if es_madre(i):
            continue
        volvio = False
        devuelto_el = None
        for h in sorted(i["history"]["nodes"], key=lambda h: h["createdAt"]):
            if not h["fromState"] or not h["toState"]:
                continue
            antes, despues = h["fromState"]["name"].lower(), h["toState"]["name"].lower()
            dia = datetime.fromisoformat(h["createdAt"].replace("Z", "+00:00")).astimezone(ARGENTINA).date().isoformat()
            movio_qa = (h["actor"] or {}).get("displayName") in PERSONAS_QA
            if modulo(i) and antes in ESTADOS_DEV and despues in ARREGLADO:
                dias["arreglados"][dia].add(i["identifier"])
                if volvio:
                    dias["reabiertos"][dia].add(i["identifier"])
            if movio_qa and antes in ESTADOS_QA and despues == "done":
                dias["aprobados"][dia].add(i["identifier"])
            if movio_qa and antes in ESTADOS_QA and despues in ESTADOS_DEV:
                dias["devueltos"][dia].add(i["identifier"])
                devuelto_el = dia
                volvio = True
            if movio_qa and antes in ESTADOS_DEV and despues == "done" and devuelto_el:
                dias["devueltos"][devuelto_el].discard(i["identifier"])
            if despues in ESTADOS_QA:
                devuelto_el = None
    return dias


def resumen_devueltos(s, dias):
    """Tickets distintos en esos días: uno que rebota varias veces cuenta una sola.

    De varias veces: QA lo devolvió en más de uno de esos días.
    """
    veces = Counter(t for d in dias for t in s["devueltos"][d])
    revisados = set(veces).union(*(s["aprobados"][d] for d in dias))
    return {"dias": len(dias), "tickets": len(veces), "varias_veces": sum(n > 1 for n in veces.values()),
            "revisados": len(revisados)}


def resumen_reabiertos(s, dias):
    """Tickets distintos arreglados en esos días, y cuántos de ellos ya había devuelto QA."""
    distintos = lambda serie: len(set().union(*(s[serie][d] for d in dias)))
    return {"dias": len(dias), "tickets": distintos("reabiertos"), "arreglados": distintos("arreglados")}


def objetivo(clave_linear, o):
    hijos = post("https://api.linear.app/graphql", clave_linear, Q_HIJOS, {"id": o["madre"]})["issue"]["children"]["nodes"]
    tickets = [{"id": h["identifier"], "etapa": ETAPAS.get(h["state"]["name"].lower())}
               for h in hijos if not ETIQUETAS_NOTA & {e["name"] for e in h["labels"]["nodes"]}]
    etapas = Counter(t["etapa"] for t in tickets)
    return {**o, "etapas": {e: etapas[e] for e in dict.fromkeys(ETAPAS.values())},
            "faltan": [t for e in ("por_hacer", "en_curso") for t in tickets if t["etapa"] == e]}


def generar(clave_linear, datos, ahora):
    hoy = ahora.astimezone(ARGENTINA).date()
    dias = [(hoy - timedelta(days=n)).isoformat() for n in reversed(range(DIAS))]
    s = series(movimientos(clave_linear, max(dias[0], INICIO_LINEAR)))
    por_dia = lambda serie: [{"dia": d, "n": len(s[serie][d]) if d >= INICIO_LINEAR else None} for d in dias]
    qa = datos["qa_total"]
    p = datos["prs"]
    return {
        "actualizado": ahora.isoformat(timespec="seconds"),
        "linear": datos["linear"],
        "bugs": {"total": datos["bugs"]["total"], "modulos": datos["bugs"]["modulos"], "arreglados": por_dia("arreglados"),
                 "reabiertos_resumen": resumen_reabiertos(s, dias[-DIAS_RESUMEN:])},
        "prs": {"total": p["abiertos"], "sin_revisar": p["sin_revisar"], "con_comentarios": p["con_comentarios"],
                "aprobados": p["aprobados"], "mergeados": p["mergeados_por_dia"][-DIAS:]},
        "qa": {"total": qa["listo"] + qa["en_qa"], "listo": qa["listo"], "en_qa": qa["en_qa"],
               "pendientes_staging": p["pendientes_staging"],
               "aprobados": por_dia("aprobados"), "devueltos": por_dia("devueltos"),
               "devueltos_resumen": resumen_devueltos(s, dias[-DIAS_RESUMEN:])},
        "objetivos": [objetivo(clave_linear, o) for o in OBJETIVOS],
    }


def main():
    clave = os.environ.get("LINEAR_API_KEY")
    if not clave:
        sys.exit("Falta LINEAR_API_KEY")
    with open("data.json", encoding="utf-8") as f:
        datos = json.load(f)
    semanal = generar(clave, datos, datetime.now(timezone.utc))
    with open("semanal.json", "w", encoding="utf-8") as f:
        json.dump(semanal, f, ensure_ascii=False, indent=1)
        f.write("\n")
    print(f"semanal.json: {semanal['bugs']['total']} bugs, {semanal['prs']['total']} PRs, {semanal['qa']['total']} en QA")


if __name__ == "__main__":
    main()
