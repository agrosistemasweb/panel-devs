"""Genera data.json para el panel de devs: sólo números e IDs de tickets, nunca títulos.

Lee LINEAR_API_KEY (sólo lectura) y AGROSYS_TOKEN (lectura del repo agrosistemasweb/agrosys).
"""

import json
import os
import sys
import urllib.request
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

DEVS = [
    {"nombre": "Facundo Martín", "ini": "FM", "linear": "famacartin", "github": "facumartinn"},
    {"nombre": "Ignacio Martín", "ini": "IM", "linear": "ignacio.martin", "github": "igMartin"},
    {"nombre": "Matías Gummá", "ini": "MG", "linear": "matiasgumma", "github": "matigumma"},
    {"nombre": "Matías Martín", "ini": "MM", "linear": "matiasmartin766", "github": "matiasmartin4"},
    {"nombre": "Pablo Muller", "ini": "PM", "linear": "pablo.muller", "github": "pmuller2010"},
    {"nombre": "Tiago Roccatagliata", "ini": "TR", "linear": "tiago.roccatagliata", "github": "TiagoRoccatagliata"},
]
QA = [{"nombre": "Laura Mignanelli", "ini": "LM", "linear": "laura.mignanelli"}]
ETIQUETA_DE = {"sin usuario: tiago roccatagliata": "tiago.roccatagliata"}

EQUIPOS = ["AS", "PMC"]
ESTADOS_TODO = {"pendiente", "reabierta", "todo"}
ESTADOS_EN_CURSO = {"en curso", "in progress"}
ESTADOS_DEV = ESTADOS_TODO | ESTADOS_EN_CURSO
ESTADOS_BLOQUEADO = {"blockeada", "blocked"}
ESTADOS_REVISION = {"in review"}
# Mergeado en development, falta staging: lo sube Matías Gummá. Se le muestra aparte, no suma a su Total.
ESTADOS_PROMOCION = {"in development"}
RESPONSABLE_PROMOCION = "matiasgumma"
ESTADOS_QA = {"listo para qa": "listo", "en qa": "en_qa", "ready for qa": "listo", "in qa": "en_qa"}
MODULOS = {
    "Granos": "Granos",
    "Contable (piloto ClickUp)": "Contable",
    "Insumos (piloto ClickUp)": "Insumos",
    "Fletes (piloto ClickUp)": "Fletes",
    "Sueldos (piloto ClickUp)": "Sueldos",
    "Negocios y Cupos (piloto ClickUp)": "Negocios y Cupos",
}
# Etiquetas del grupo «Modulo»: valen como módulo aunque el ticket esté en otro proyecto.
GRUPO_MODULO = "Modulo"
ETIQUETAS_MODULO = {
    "Insumos": "Insumos",
    "Contable": "Contable",
    "Core / Contable": "Contable",
    "Fletes": "Fletes",
    "Sueldos": "Sueldos",
    "Negocios y Cupos": "Negocios y Cupos",
}
# Trabajo que no es bug de módulo aunque lleve la etiqueta.
PROYECTOS_SIN_BUGS = {"Seguridad", "Actualizaciones", "Generales Agrosys"}
NOMBRES_MODULOS = list(dict.fromkeys([*MODULOS.values(), *ETIQUETAS_MODULO.values()]))
REPO = "agrosistemasweb/agrosys"
ARGENTINA = timezone(timedelta(hours=-3))
DIAS_GRAFICO = 15


def post(url, token, query, variables, auth_prefix=""):
    body = json.dumps({"query": query, "variables": variables}).encode()
    req = urllib.request.Request(url, data=body, headers={
        "Authorization": auth_prefix + token,
        "Content-Type": "application/json",
        "User-Agent": "panel-devs",
    })
    with urllib.request.urlopen(req, timeout=60) as r:
        datos = json.load(r)
    if datos.get("errors"):
        raise RuntimeError(datos["errors"][0].get("message"))
    return datos["data"]


Q_LINEAR = """
query($equipos: [String!], $despues: String) {
  organization { urlKey }
  issues(first: 200, after: $despues, filter: {
    team: { key: { in: $equipos } },
    state: { type: { nin: ["completed", "canceled", "duplicate"] } }
  }) {
    pageInfo { hasNextPage endCursor }
    nodes {
      identifier
      state { name }
      assignee { displayName }
      project { name }
      team { key }
      labels { nodes { name parent { name } } }
      parent { identifier }
      children(first: 1, filter: { state: { type: { nin: ["completed", "canceled", "duplicate"] } } }) { nodes { id } }
    }
  }
}"""


def issues_linear(clave):
    todos, despues, url_key = [], None, None
    while True:
        d = post("https://api.linear.app/graphql", clave, Q_LINEAR, {"equipos": EQUIPOS, "despues": despues})
        url_key = d["organization"]["urlKey"]
        todos += d["issues"]["nodes"]
        if not d["issues"]["pageInfo"]["hasNextPage"]:
            return todos, url_key
        despues = d["issues"]["pageInfo"]["endCursor"]


def dueno(issue):
    for etiqueta in issue["labels"]["nodes"]:
        if etiqueta["name"].lower() in ETIQUETA_DE:
            return ETIQUETA_DE[etiqueta["name"].lower()]
    return (issue.get("assignee") or {}).get("displayName")


def modulo(issue):
    if issue["team"]["key"] != "PMC":
        return None
    proyecto = (issue.get("project") or {}).get("name")
    if proyecto in MODULOS:
        return MODULOS[proyecto]
    if proyecto in PROYECTOS_SIN_BUGS:
        return None
    for etiqueta in issue["labels"]["nodes"]:
        if (etiqueta.get("parent") or {}).get("name") == GRUPO_MODULO and etiqueta["name"] in ETIQUETAS_MODULO:
            return ETIQUETAS_MODULO[etiqueta["name"]]
    return None


def es_madre(issue):
    """Con hijos abiertos cuentan los hijos. Sin hijos abiertos, la tarea madre cuenta como un ticket más."""
    return bool(issue["children"]["nodes"])


Q_PRS = """
query($q: String!, $despues: String) {
  search(query: $q, type: ISSUE, first: 100, after: $despues) {
    issueCount
    pageInfo { hasNextPage endCursor }
    nodes {
      ... on PullRequest {
        number isDraft baseRefName reviewDecision
        author { login }
        reviews(first: 30) { nodes { author { login } } }
        comments(first: 30) { nodes { author { login } } }
      }
    }
  }
}"""


def buscar_prs(token, consulta):
    todos, despues = [], None
    while True:
        d = post("https://api.github.com/graphql", token, Q_PRS, {"q": consulta, "despues": despues}, "bearer ")
        todos += d["search"]["nodes"]
        if not d["search"]["pageInfo"]["hasNextPage"]:
            return todos
        despues = d["search"]["pageInfo"]["endCursor"]


def mergeados_por_dia(token, ahora):
    """PRs mergeados por día, hora argentina, de los últimos DIAS_GRAFICO días (hoy incluido)."""
    hoy = ahora.astimezone(ARGENTINA).date()
    dias = [(hoy - timedelta(days=n)).isoformat() for n in reversed(range(DIAS_GRAFICO))]
    partes = " ".join(
        f'd{n}: search(type: ISSUE, query: "repo:{REPO} is:pr is:merged '
        f'merged:{dia}T00:00:00-03:00..{dia}T23:59:59-03:00") {{ issueCount }}'
        for n, dia in enumerate(dias))
    d = post("https://api.github.com/graphql", token, f"{{ {partes} }}", {}, "bearer ")
    return [{"dia": dia, "n": d[f"d{n}"]["issueCount"]} for n, dia in enumerate(dias)]


def get_github(token, ruta):
    req = urllib.request.Request(f"https://api.github.com/repos/{REPO}/{ruta}",
                                 headers={"Authorization": "bearer " + token, "User-Agent": "panel-devs"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)


def pendientes_staging(token):
    """PRs mergeados en development que todavía no están en la versión publicada de staging.

    Publicada = el último commit de staging cuya imagen se construyó bien: con la imagen fallando,
    la rama staging avanza pero lo que QA ve no.
    """
    corridas = get_github(token, "actions/workflows/imagen-docker.yml/runs?branch=staging&status=success&per_page=1")
    publicada = corridas["workflow_runs"][0]["head_sha"]
    base = get_github(token, f"compare/{publicada}...development?per_page=1")["merge_base_commit"]
    corte = datetime.fromisoformat(base["commit"]["committer"]["date"])
    # GitHub anota el merge un segundo después del commit: sin el margen entra el PR que ya está en staging.
    corte = (corte + timedelta(seconds=3)).isoformat()
    consulta = f"repo:{REPO} is:pr is:merged base:development merged:>{corte}"
    d = post("https://api.github.com/graphql", token, "query($q: String!) { search(query: $q, type: ISSUE) { issueCount } }",
             {"q": consulta}, "bearer ")
    return d["search"]["issueCount"]


def estado_revision(pr):
    if pr.get("reviewDecision") == "APPROVED":
        return "aprobados"
    autor = (pr.get("author") or {}).get("login")
    otros = [n for n in pr["reviews"]["nodes"] + pr["comments"]["nodes"]
             if (n.get("author") or {}).get("login") not in (autor, None)]
    return "con_comentarios" if otros else "sin_revisar"


def generar(clave_linear, token_github, ahora):
    issues, url_key = issues_linear(clave_linear)
    bugs_modulo, bugs_otros = Counter(), Counter()
    # La tarjeta cuenta lo mismo que la columna Bugs de la tabla; el resto va aparte.
    bugs_bloqueados = bugs_en_development = bugs_sin_dev = 0
    por_entrar_qa = 0
    por_dev = {d["linear"]: {"total": 0, "todo": 0, "en_curso": 0, "en_development": 0, "bugs": 0, "revision": 0, "grupos": defaultdict(list)}
               for d in DEVS}
    por_qa = {q["linear"]: Counter() for q in QA}
    en_qa_todos = Counter()
    fuera = Counter()

    for i in issues:
        if es_madre(i):
            continue
        estado = i["state"]["name"].lower()
        proyecto = (i.get("project") or {}).get("name")
        mod = modulo(i)
        es_bug = mod is not None
        quien = dueno(i)
        asignado = (i.get("assignee") or {}).get("displayName")
        if asignado in por_qa and estado not in ESTADOS_QA and estado not in ESTADOS_PROMOCION:
            if estado in ESTADOS_DEV:
                por_qa[asignado]["pendientes"] += 1
            elif estado in ESTADOS_BLOQUEADO:
                por_qa[asignado]["bloqueados"] += 1
        activo = estado in ESTADOS_DEV or estado in ESTADOS_BLOQUEADO or estado in ESTADOS_REVISION
        if activo and quien not in por_dev and asignado not in por_qa:
            fuera[quien or "Sin asignar"] += 1
        if estado in ESTADOS_PROMOCION:
            por_entrar_qa += 1
            bugs_en_development += es_bug
            por_dev[RESPONSABLE_PROMOCION]["en_development"] += 1
        elif estado in ESTADOS_DEV:
            if es_bug and quien in por_dev:
                bugs_modulo[mod] += 1
            elif es_bug:
                bugs_sin_dev += 1
            elif i["team"]["key"] == "PMC":
                bugs_otros[proyecto or "Sin proyecto"] += 1
            if quien in por_dev:
                d = por_dev[quien]
                d["total"] += 1
                d["todo"] += estado in ESTADOS_TODO
                d["en_curso"] += estado in ESTADOS_EN_CURSO
                d["bugs"] += es_bug
                d["grupos"][(i.get("parent") or {}).get("identifier")].append(i["identifier"])
        elif estado in ESTADOS_BLOQUEADO:
            bugs_bloqueados += es_bug
        elif estado in ESTADOS_REVISION:
            if asignado in por_dev:
                por_dev[asignado]["revision"] += 1
        elif estado in ESTADOS_QA:
            en_qa_todos[ESTADOS_QA[estado]] += 1
            # En QA manda el asignado real: la etiqueta «sin usuario» no reatribuye.
            if asignado in por_qa:
                por_qa[asignado][ESTADOS_QA[estado]] += 1

    abiertos = buscar_prs(token_github, f"repo:{REPO} is:pr is:open")
    # Siete días con hoy incluido, hora argentina: igual que las últimas 7 barras del gráfico.
    desde = (ahora.astimezone(ARGENTINA) - timedelta(days=6)).strftime("%Y-%m-%dT00:00:00-03:00")
    mergeados = buscar_prs(token_github, f"repo:{REPO} is:pr is:merged merged:>={desde}")

    prs_autor, borradores_autor, revision = Counter(), Counter(), Counter()
    for pr in abiertos:
        autor = (pr.get("author") or {}).get("login")
        if pr["isDraft"]:
            borradores_autor[autor] += 1
            continue
        prs_autor[autor] += 1
        revision[estado_revision(pr)] += 1

    devs = []
    for d in DEVS:
        x = por_dev[d["linear"]]
        grupos = sorted(x["grupos"].items(), key=lambda g: (g[0] is None, -len(g[1]), g[0] or ""))
        devs.append({
            "nombre": d["nombre"],
            "ini": d["ini"],
            "total": x["total"],
            "todo": x["todo"],
            "en_curso": x["en_curso"],
            "en_development": x["en_development"],
            "bugs": x["bugs"],
            "revision": x["revision"],
            "prs": prs_autor[d["github"]],
            "borradores": borradores_autor[d["github"]],
            "grupos": [{"madre": madre, "tickets": sorted(ids)} for madre, ids in grupos],
        })

    otros = bugs_otros.most_common()
    return {
        "actualizado": ahora.isoformat(timespec="seconds"),
        "linear": f"https://linear.app/{url_key}/issue/",
        "bugs": {
            "total": sum(bugs_modulo.values()),
            "bloqueados": bugs_bloqueados,
            "en_development": bugs_en_development,
            "sin_dev": bugs_sin_dev,
            "modulos": [{"nombre": m, "n": bugs_modulo[m]} for m in NOMBRES_MODULOS],
            "otros": [{"nombre": n, "n": c} for n, c in otros],
        },
        "devs": devs,
        "prs": {
            "abiertos": sum(prs_autor.values()),
            "borradores": sum(borradores_autor.values()),
            "sin_revisar": revision["sin_revisar"],
            "con_comentarios": revision["con_comentarios"],
            "aprobados": revision["aprobados"],
            "pendientes_staging": pendientes_staging(token_github),
            "mergeados_7d": len(mergeados),
            "mergeados_por_dia": mergeados_por_dia(token_github, ahora),
            "a_staging_7d": sum(pr.get("baseRefName") == "staging" for pr in mergeados),
        },
        "qa_total": {"listo": en_qa_todos["listo"], "en_qa": en_qa_todos["en_qa"]},
        "qa": [{"nombre": q["nombre"], "ini": q["ini"],
                "listo": por_qa[q["linear"]]["listo"], "en_qa": por_qa[q["linear"]]["en_qa"],
                "por_entrar": por_entrar_qa,
                "pendientes": por_qa[q["linear"]]["pendientes"],
                "bloqueados": por_qa[q["linear"]]["bloqueados"]} for q in QA],
        "fuera": [{"nombre": n, "n": c} for n, c in fuera.most_common()],
    }


def main():
    clave, token = os.environ.get("LINEAR_API_KEY"), os.environ.get("AGROSYS_TOKEN")
    if not clave or not token:
        sys.exit("Faltan LINEAR_API_KEY o AGROSYS_TOKEN")
    datos = generar(clave, token, datetime.now(timezone.utc))
    destino = sys.argv[1] if len(sys.argv) > 1 else "data.json"
    with open(destino, "w", encoding="utf-8") as f:
        json.dump(datos, f, ensure_ascii=False, indent=1)
        f.write("\n")
    print(f"{destino}: {datos['bugs']['total']} bugs, {sum(d['total'] for d in datos['devs'])} tickets de devs, "
          f"{datos['prs']['abiertos']} PRs abiertos")


if __name__ == "__main__":
    main()
