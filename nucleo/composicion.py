"""Combinaciones de efectos que un contrato no puede conceder sin aceptarlas por escrito.

La tabla vive en `gobierno/composiciones.json`. Es una lista mínima, no una garantía.
Cualquier duda cierra: tabla ilegible, cúpula de nivel desconocido o repositorio sin
visibilidad declarada cuentan como el caso peligroso.
"""
import fnmatch
import json
import os
from functools import lru_cache
from pathlib import Path

TABLA = Path(__file__).resolve().parent.parent / "gobierno/composiciones.json"
CONDICIONES = {"cupula_desde", "repo_publico", "escribe_en"}
NIVELES = {"N1": 1, "N2": 2, "N3": 3, "N4": 4, "N4A": 4, "N4B": 5}


def registro_cupulas(pol):
    ruta = pol.get("registro_cupulas")
    if not ruta:
        return {}
    try:
        return json.loads(Path(os.path.expanduser(ruta)).read_text(encoding="utf-8")).get("domes", {})
    except (OSError, ValueError):
        return {}


def tabla(efectos_validos=None):
    """Las entradas de la tabla; ValueError si no se puede confiar en ella."""
    try:
        entradas = json.loads(TABLA.read_text(encoding="utf-8"))["composiciones"]
        if not entradas:
            raise ValueError("vacía")
        for r in entradas:
            si, grupos = r.get("si", {}), r["efectos"]
            bien = (str(r["id"]).strip() and str(r["motivo"]).strip() and grupos
                    and all(isinstance(g, list) and g for g in grupos)
                    and set(si) <= CONDICIONES and si.get("cupula_desde", "N1") in NIVELES
                    and (efectos_validos is None or {x for g in grupos for x in g} <= efectos_validos))
            if not bien:
                raise ValueError("entrada mal formada")
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as ex:
        raise ValueError(f"tabla de composiciones ilegible o inválida ({ex}): {TABLA}") from ex
    return entradas


def _se_solapan(a, b):
    """¿Hay alguna ruta que case a la vez con los globs `a` y `b`? Como en la puerta, `*` cruza `/`."""
    def piezas(g):
        out, i = [], 0
        while i < len(g):
            fin = g.find("]", i + 2) if g[i] == "[" else -1
            out.append("?" if fin > 0 else g[i])  # una clase [..] se trata como «cualquier carácter»
            i = fin + 1 if fin > 0 else i + 1
        return tuple(out)

    x, y = piezas(a), piezas(b)

    @lru_cache(maxsize=None)
    def casa(i, j):
        if i == len(x):
            return all(c == "*" for c in y[j:])
        if j == len(y):
            return all(c == "*" for c in x[i:])
        if x[i] == "*":
            return casa(i + 1, j) or casa(i, j + 1)
        if y[j] == "*":
            return casa(i, j + 1) or casa(i + 1, j)
        return ("?" in (x[i], y[j]) or x[i] == y[j]) and casa(i + 1, j + 1)

    return casa(0, 0)


def _escribe_en(ambito, destinos):
    # Un destino queda fuera solo si una ruta vetada (literales y `*`) lo contiene entero.
    vetadas = [v for v in ambito.get("vetadas", []) if "?" not in v and "[" not in v]
    libres = [d for d in destinos if not any(fnmatch.fnmatchcase(d, v) for v in vetadas)]
    return any(_se_solapan(g, d) for g in ambito.get("escritura", []) for d in libres)


def _cupula_desde(cupulas, minimo, registro):
    for nombre in cupulas:
        nivel = str((registro.get(nombre) or {}).get("confidentiality", "")).strip().upper()
        if NIVELES.get(nivel, 99) >= NIVELES[minimo]:
            return True
    return False


def _completa(c, regla, registro):
    efectos = set(c["autoridad"].get("efectos", []))
    if not all(efectos & set(grupo) for grupo in regla["efectos"]):
        return False
    si, contexto = regla.get("si", {}), c.get("contexto", {})
    if "cupula_desde" in si and not _cupula_desde(contexto.get("cupulas", []), si["cupula_desde"], registro):
        return False
    if si.get("repo_publico") and contexto.get("repo_visibilidad") == "privado":
        return False
    return "escribe_en" not in si or _escribe_en(c["ambito"], si["escribe_en"])


def aceptadas(c):
    """Las declaraciones bien formadas de `composiciones_aceptadas`."""
    lista = c.get("composiciones_aceptadas", [])
    return [a for a in lista if isinstance(a, dict) and str(a.get("id", "")).strip()
            and str(a.get("motivo", "")).strip()] if isinstance(lista, list) else []


def errores(c, politica, efectos_validos):
    """Por qué no se puede aprobar el contrato; lista vacía si se puede."""
    try:
        reglas = tabla(efectos_validos)
    except ValueError as ex:
        return [str(ex)]
    contexto = c.get("contexto", {})
    cupulas = contexto.get("cupulas", []) if isinstance(contexto, dict) else None
    if not isinstance(cupulas, list) or not all(isinstance(x, str) for x in cupulas):
        return ["contexto.cupulas debe ser una lista de nombres de cúpula"]
    e = []
    declaradas, buenas = c.get("composiciones_aceptadas", []), aceptadas(c)
    conocidas = {r["id"] for r in reglas}
    if not isinstance(declaradas, list) or len(declaradas) != len(buenas) \
            or any(a["id"] not in conocidas for a in buenas):
        e.append("composiciones_aceptadas debe ser una lista de {id, motivo} con id de la tabla y motivo")
    ya = {a["id"] for a in buenas}
    registro = registro_cupulas(politica)
    e += [f"combinación no aceptada {r['id']}: {r['motivo']} Quita uno de los permisos o decláralo en "
          "composiciones_aceptadas con su motivo"
          for r in reglas if r["id"] not in ya and _completa(c, r, registro)]
    return e
