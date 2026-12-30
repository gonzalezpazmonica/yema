"""Puerta de efectos: decide si una herramienta puede actuar bajo el contrato activo.

Hook PreToolUse (formato Claude Code): JSON por stdin; exit 0 permite,
exit 2 bloquea con el motivo en stderr. Cualquier error bloquea.
Sin contrato vigente solo se permiten los efectos de `efectos_sin_contrato`.
"""
import fnmatch
import hashlib
import glob
import json
import re
import os
import shlex
import shutil
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from nucleo import aislar, contrato, evidencia, firma  # noqa: E402

INTERNAS = {"TodoWrite", "AskUserQuestion", "ToolSearch", "EnterPlanMode", "ExitPlanMode", "ListAgents", "Skill"}
LECTURA = {"Read", "Glob", "Grep", "LS", "NotebookRead"}
ESCRITURA = {"Write", "Edit", "MultiEdit", "NotebookEdit"}
RED = {"WebFetch", "WebSearch"}
DELEGACION = {"Agent", "Task", "SendMessage"}
CUPULA_METADATOS = {"vault_domes", "vault_health", "vault_rag_status"}


def cupula_de(entrada):
    """El servidor de cúpulas llama «vault» al parámetro; se acepta también «dome»."""
    return entrada.get("vault") or entrada.get("dome")


CUPULA_ESCRITURA = {"vault_write", "vault_rag_sync", "vault_index"}
# Lo que Yema lee sale a un modelo en la nube: nada por encima de N2.
NIVELES_ALTOS = ("N3", "N4")
NIVEL_EN_NOTA = re.compile(r"^(?:confidentiality|confidencialidad|nivel)\s*:\s*(N[1-4]b?)\b", re.I | re.M)


def _registro_cupulas(pol):
    ruta = pol.get("registro_cupulas")
    if not ruta:
        return {}
    try:
        return json.loads(Path(os.path.expanduser(ruta)).read_text(encoding="utf-8")).get("domes", {})
    except (OSError, ValueError):
        return {}


def legible_por_nivel(pol, cupula):
    """«nivel:N1» en `cupulas_lectura` permite las que el registro local declara N1, sin nombrarlas aquí. Ningún otro nivel vale."""
    d = _registro_cupulas(pol).get(cupula) if cupula else None
    return bool(d) and "nivel:N1" in pol.get("cupulas_lectura", []) and str(d.get("confidentiality", "")).strip().upper() == "N1"


def nivel_alto_en_lectura(pol, cupula, ruta=None):
    """Alarma, no defensa principal: motivo si la cúpula o la nota son N3+; None si no.

    Si salta, busca por qué esa nota está en una cúpula legible; no amplíes la lista.
    """
    registro = _registro_cupulas(pol)
    d = registro.get(cupula)
    if not d:
        return None
    nivel = str(d.get("confidentiality", ""))
    if nivel.upper().startswith(NIVELES_ALTOS):
        return f"la cúpula {cupula} es {nivel}: nunca sale a la nube"
    if not ruta:
        return None
    base = Path(os.path.realpath(os.path.expanduser(d.get("path", ""))))
    nota = Path(os.path.realpath(base / ruta))
    if base not in nota.parents:
        return f"la ruta {ruta!r} sale de la cúpula {cupula}"
    try:
        cabeza = nota.read_text(encoding="utf-8", errors="replace")[:2000]
    except OSError:
        return None
    m = NIVEL_EN_NOTA.search(cabeza)
    if m and m.group(1).upper().startswith(NIVELES_ALTOS):
        return f"la nota {ruta} es {m.group(1)} dentro de {cupula}: nunca sale a la nube"
    return None
METACARACTERES = set(";|&`$<>()\n\\")
PROTEGIDAS = ("nucleo", "gobierno", "contratos", "evidencia", ".claude")
IDENTIDAD = ("AGENTS.md", "CLAUDE.md", "ALMA.md")
GOBIERNO_LIBRE = {"--help", "-h", "ayuda", "aprende", "estado", "validar", "resumen", "evidencia", "admitir", "suspender", "revocar", "cuidado", "copia",
                  "checkpoint", "prueba", "savia"}
TRANSICIONES_LIBRES = {"borrador", "cuestionado", "candidato", "en_revision", "rechazado", "validando"}
MODOS_SIN_PREGUNTA = {"bypassPermissions", "dontAsk"}
# Lectores inertes: leen o listan, no escriben ni ejecutan otros programas. Sin ellos no hay E0 útil.
LECTORES = {"ls", "find", "cat", "head", "tail", "wc", "grep", "tree", "pwd", "stat", "file", "du", "realpath", "diff"}
FIND_PELIGROSO = {"-exec", "-execdir", "-ok", "-okdir", "-delete", "-fprint", "-fprint0", "-fprintf", "-fls"}
GREP_RECURSIVO = ("-r", "-R", "--recursive", "--dereference-recursive", "-d", "--directories")


class _Preguntar:
    """Decisión «pregunta a la persona». Es falsa: quien no la entienda, deniega."""

    def __bool__(self):
        return False

    def __repr__(self):
        return "PREGUNTAR"


PREGUNTAR = _Preguntar()
EJECUTABLES_ESTADO = ("casa/*",)
PUSH_PELIGROSO = ("-f", "--force", "--force-with-lease", "--mirror", "--all", "--delete", "-d", "--prune")


def _politica(raiz):
    return json.loads((raiz / "gobierno/politica.json").read_text(encoding="utf-8"))


def estado_de(raiz, pol):
    """Estado privado (contratos reales, evidencia, memoria, buzón), fuera del repo.

    YEMA_ESTADO o `estado` en la política; sin ninguno, el propio repo (modo pruebas)."""
    e = os.environ.get("YEMA_ESTADO") or pol.get("estado")
    return Path(os.path.realpath(os.path.expanduser(e))) if e else Path(os.path.realpath(raiz))


def activo(raiz, pol, ahora):
    """(contrato vigente o None, motivo si hay uno declarado pero no vale)."""
    raiz = estado_de(raiz, pol)
    puntero = raiz / "contratos/ACTIVO"
    if not puntero.exists():
        return None, "sin contrato activo"
    cid = puntero.read_text(encoding="utf-8").strip()
    ruta = raiz / "contratos" / f"{cid}.json"
    if not cid or "/" in cid or not ruta.exists():
        return None, "contrato no vigente: ACTIVO apunta a un contrato inexistente"
    c = contrato.cargar(ruta)
    ok, motivo = contrato.vigente(c, pol, ahora)
    if ok and pol.get("firma_aprobacion") and not firma.verificar(c, firma.clave(raiz)):
        ok, motivo = False, "contrato no vigente: la aprobación no tiene una firma válida"
    elif ok and pol.get("firma_aprobacion") and c["autoridad"]["aprobacion"].get("politica") != huella_politica(pol):
        ok, motivo = False, "contrato no vigente: la política cambió desde la aprobación; hay que volver a aprobarlo"
    return (c, "") if ok else (None, motivo)


def _real(ruta, cwd):
    p = Path(os.path.expanduser(str(ruta)))
    return Path(os.path.realpath(p if p.is_absolute() else Path(cwd) / p))


def _dentro(p, base):
    return p == base or base in p.parents


def _coincide(rel, globs):
    return any(fnmatch.fnmatch(rel, g) for g in globs)


def _toca_protegida(p, raiz, estado, pol):
    if _dentro(p, estado):
        rel = str(p.relative_to(estado))
        return not _coincide(rel, list(EJECUTABLES_ESTADO) + pol.get("zonas_libres", []))
    return any(_dentro(p, raiz / d) for d in PROTEGIDAS) or p in [raiz / f for f in IDENTIDAD]


def _orden_casa(norm, patron):
    """Prefijo por tokens; cada token del patrón admite comodines (fnmatch)."""
    return len(norm) >= len(patron) and all(fnmatch.fnmatchcase(t, p) for t, p in zip(norm, patron))


def _vetada(real, pol):
    if firma.CARPETA in Path(real).parts:
        return True  # la clave de aprobación nunca entra en el contexto
    for g in pol.get("lectura_vetada", []):
        g = os.path.expanduser(g)
        if fnmatch.fnmatch(str(real), g) or ("/" not in g and fnmatch.fnmatch(real.name, g)):
            return True
    if any(ch in str(real) for ch in "*?["):
        # Un comodín se expande al ejecutar: se juzga también lo que abriría, no solo el texto.
        return any(_vetada(Path(os.path.realpath(x)), pol) for x in glob.glob(str(real)))
    return False


def _vetada_dentro(carpeta, pol, estado):
    """Primera zona vetada que cuelga de la carpeta (Grep lee contenido recursivamente); None si ninguna."""
    carpeta = Path(carpeta)
    zonas = [Path(os.path.realpath(estado)) / firma.CARPETA]
    for g in pol.get("lectura_vetada", []):
        g = os.path.expanduser(g)
        if "/" not in g:
            continue  # patrones por nombre (*.env): se juzgan fichero a fichero
        fijo = re.split(r"[*?\[]", g, maxsplit=1)[0]
        zonas.append(Path(os.path.realpath(fijo if fijo.endswith("/") else os.path.dirname(fijo) or "/")))
    for z in zonas:
        if z == carpeta or carpeta in z.parents:
            return z
    return None


SECRETOS = (
    re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{20,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"(?<=://)[^/\s@]+@"),
)
CLAVE_VALOR = re.compile(r"(?i)(\b(?:password|passwd|pwd|token|secret|api[_-]?key|apikey)\s*[=:]\s*|"
                         r"--?(?:password|token|secret|api-key)(?:\s+|=))(\S+)")


def redactar(texto):
    """El texto sin nada que parezca un secreto: ni los motivos ni la evidencia lo repiten."""
    texto = CLAVE_VALOR.sub(lambda m: m.group(1) + "***", str(texto))
    for patron in SECRETOS:
        texto = patron.sub("***", texto)
    return texto


def huella_politica(pol):
    """Huella de la política: la aprobación la fija para que un cambio de reglas no pase inadvertido."""
    canon = json.dumps(pol, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canon.encode()).hexdigest()


COAUTOR = re.compile(r"Co-Authored-By: [^\s<>\"'`$\\;|&()]+(?: [^\s<>\"'`$\\;|&()]+)* "
                     r"(<[\w.+-]+@[\w-]+(?:\.[\w-]+)+>)")


def _comillas_al_final(texto):
    """Comilla abierta al terminar el texto («'» o «\"») o None."""
    estado = None
    for ch in texto:
        if estado is None and ch in "'\"":
            estado = ch
        elif ch == estado:
            estado = None
    return estado


def sin_coautor(cmd):
    """La orden sin el «<correo>» del trailer «Co-Authored-By: Nombre <correo>» de un `git commit`.

    Solo vale si el trailer es todo el argumento (abre y cierra la misma comilla) y la orden es un
    commit; cualquier otro «<» o «>» se queda y la orden se rechaza como siempre."""
    try:
        toks = shlex.split(cmd)
    except ValueError:
        return cmd
    i = 1
    while i < len(toks) and toks[i].startswith("-"):
        i += 2 if toks[i] == "-C" else 1
    if not toks or os.path.basename(toks[0]) != "git" or toks[i:i + 1] != ["commit"]:
        return cmd
    salida, pos = "", 0
    for m in COAUTOR.finditer(cmd):
        ini = m.start()
        q = cmd[ini - 1] if ini else ""
        if q in ("'", '"') and _comillas_al_final(cmd[:ini - 1]) is None and cmd[m.end():m.end() + 1] == q:
            salida += cmd[pos:m.start(1)]
            pos = m.end(1)
    return salida + cmd[pos:]


def clasificar_orden(cmd):
    """(efecto, tokens normalizados, rutas -C) o (None, motivo, [])."""
    if any(ch in METACARACTERES for ch in sin_coautor(cmd)):
        return None, "orden compuesta, con redirección o sustitución: pártela en órdenes simples", []
    try:
        toks = shlex.split(cmd)
    except ValueError:
        return None, "orden ilegible", []
    if not toks:
        return None, "orden vacía", []
    prog, rutas, norm = os.path.basename(toks[0]), [], [os.path.basename(toks[0])]
    if prog == "git":
        i = 1
        while i < len(toks) and toks[i].startswith("-"):
            if toks[i] in ("-C", "-c") and i + 1 < len(toks):
                if toks[i] == "-C":
                    rutas.append(toks[i + 1])
                else:
                    return None, "git -c cambia la configuración: no permitido", []
                i += 2
            else:
                i += 1
        resto = toks[i:]
        norm += resto
        sub = resto[0] if resto else ""
        if sub == "push":
            if any(t.startswith(PUSH_PELIGROSO) or t.startswith("+") or t.startswith(":") for t in resto[1:]):
                return None, "push forzado, borrado o masivo: nunca", []
            return "git-remoto", norm, rutas
        if sub in ("fetch", "pull", "clone", "ls-remote"):
            return "red", norm, rutas
        if sub == "merge":
            return "fusionar", norm, rutas
        if sub in ("rm", "clean") or (sub == "branch" and any(t in ("-d", "-D", "--delete") for t in resto[1:])):
            return "borrar", norm, rutas
        return "git-local", norm, rutas
    norm += toks[1:]
    if prog == "gh":
        if "merge" in toks:
            return "fusionar", norm, rutas
        if toks[1:3] in (["pr", "create"], ["repo", "create"]) or "release" in toks[1:2]:
            return "publicar", norm, rutas
        return "red", norm, rutas
    if prog in ("rm", "rmdir", "unlink", "shred"):
        return "borrar", norm, rutas
    if prog in ("curl", "wget", "ssh", "scp", "rsync", "nc", "npm", "pip", "pip3", "cargo"):
        return "red", norm, rutas
    return "ejecutar", norm, rutas


def _fijado_real(ruta, base):
    p = Path(os.path.expanduser(ruta))
    return Path(os.path.realpath(p if p.is_absolute() else base / p))


def script_cambiado(norm, cwd, base, fijados):
    """Ruta del script si la orden ejecuta uno fijado en el contrato y su contenido ya no casa; si no, None."""
    ruta = contrato.script_de_orden(norm)
    if not ruta:
        return None
    real = _real(ruta, cwd)
    for fijado, h in fijados.items():
        if _fijado_real(fijado, base) == real:
            try:
                actual = hashlib.sha256(real.read_bytes()).hexdigest()
            except OSError:
                return str(real)
            return None if actual == h else str(real)
    return None


def orden_de_gobierno(cmd, raiz, cwd):
    """Argumentos de la CLI de Yema si `cmd` la invoca de verdad; si no, None."""
    if any(ch in METACARACTERES for ch in cmd):
        return None
    try:
        toks = shlex.split(cmd)
    except ValueError:
        return None
    cli, envoltorio = raiz / "nucleo/yema.py", raiz / "bin/yema"
    if len(toks) > 1 and os.path.basename(toks[0]) in ("python3", "python") and _real(toks[1], cwd) == cli:
        return toks[2:]
    if toks and "/" in toks[0] and _real(toks[0], cwd) == envoltorio:
        return toks[1:]
    if toks and toks[0] == "yema":
        en_path = shutil.which("yema")
        if en_path and Path(os.path.realpath(en_path)) == envoltorio:
            return toks[1:]
    return None


def _peligroso(cmd):
    """True si el shell interpretaría algo además de palabras literales.

    Entre comillas simples todo es literal. Entre dobles, solo `$` y la comilla invertida
    expanden. Fuera de comillas, cualquier metacarácter cuenta. Una barra invertida fuera de
    comillas simples hace literal el carácter siguiente, salvo un salto de línea, que nunca vale.
    Comillas sin cerrar: peligroso.
    """
    estado, i = "normal", 0
    while i < len(cmd):
        ch = cmd[i]
        if ch == "\n":
            return True
        if estado == "simple":
            if ch == "'":
                estado = "normal"
        elif ch == "\\":
            if i + 1 < len(cmd) and cmd[i + 1] == "\n":
                return True
            i += 1
        elif estado == "doble":
            if ch == '"':
                estado = "normal"
            elif ch in "$`":
                return True
        elif ch == "'":
            estado = "simple"
        elif ch == '"':
            estado = "doble"
        elif ch in METACARACTERES:
            return True
        i += 1
    return estado != "normal"


def lector_inerte(cmd, cwd, pol, recursivo=False):
    """True si la orden solo lee o lista y no toca nada vetado por la política."""
    if _peligroso(cmd):
        return False
    try:
        toks = shlex.split(cmd)
    except ValueError:
        return False
    if not toks or "/" in toks[0] or toks[0] not in LECTORES:
        return False
    args = toks[1:]
    if toks[0] == "find" and any(a in FIND_PELIGROSO for a in args):
        return False
    if not recursivo and toks[0] == "grep" and any(es_grep_recursivo(a) for a in args):
        return False
    return not any(_vetada(_real(x, cwd), pol) for a in args if not a.startswith("-") for x in _llaves(a))


def _llaves(t):
    """Las palabras en que bash expande las llaves de `t` ({a,b}); cada una se juzga por separado."""
    m = re.search(r"\{([^{}]*,[^{}]*)\}", t)
    if not m:
        return [t]
    return [x for alt in m.group(1).split(",") for x in _llaves(t[:m.start()] + alt + t[m.end():])]


SEPARADORES_LECTURA = set(";`$<>()\n\\")


def _sin_comillas_simples(cmd):
    """El texto con los tramos entre comillas simples vaciados (dentro todo es literal)."""
    return re.sub(r"'[^']*'", "''", cmd)


def es_grep_recursivo(a):
    return a in GREP_RECURSIVO or (a.startswith("-") and not a.startswith("--") and "r" in a.lower())


def grep_recursivo_en_ambito(cmd, cwd, pol, base, estado):
    """grep -r como lectura si todo lo que recorre está dentro del ámbito (o de alguna de las
    carpetas, si `base` es una lista) y no abarca el estado privado ni nada vetado."""
    if not lector_inerte(cmd, cwd, pol, recursivo=True):
        return False
    toks = shlex.split(cmd)
    if toks[0] != "grep" or not any(es_grep_recursivo(a) for a in toks[1:]):
        return False
    rutas = [Path(os.path.realpath(os.path.join(cwd, a))) for a in toks[1:]
             if not a.startswith("-") and os.path.exists(os.path.join(cwd, a))] or [Path(os.path.realpath(cwd))]
    zonas = [Path(os.path.realpath(estado))]
    for g in pol.get("lectura_vetada", []):
        g = os.path.expanduser(g)
        if "/" in g:
            fijo = re.split(r"[*?\\[]", g, maxsplit=1)[0]
            zonas.append(Path(os.path.realpath(fijo if fijo.endswith("/") else os.path.dirname(fijo) or "/")))
    bases = base if isinstance(base, list) else [base]
    for r in rutas:
        if not any(_dentro(r, b) for b in bases):
            return False
        if r.is_dir() and any(z == r or r in z.parents for z in zonas):
            return False
    return True


REDIRECCION_INOCUA = re.compile(r"\s2>(&1|/dev/null)(?=\s|\||$)")


def sin_redireccion_inocua(cmd):
    """Quita «2>&1» y «2>/dev/null» (solo los errores, a la salida o a la nada). Cualquier otra
    redirección se queda y hace que la orden se rechace."""
    return REDIRECCION_INOCUA.sub("", cmd)


def mkdir_en_zona_libre(cmd, cwd, estado, pol):
    if any(ch in METACARACTERES for ch in cmd):
        return False
    try:
        toks = shlex.split(cmd)
    except ValueError:
        return False
    rutas = [t for t in toks[1:] if not t.startswith("-")]
    if not toks or toks[0] != "mkdir" or not rutas or any(t not in ("-p", "--parents") for t in toks[1:] if t.startswith("-")):
        return False
    for r in rutas:
        real = _real(r, cwd)
        if not _dentro(real, estado) or not _coincide(str(real.relative_to(estado)), pol.get("zonas_libres", [])):
            return False
    return True


LECTURA_CONOCIDA = "leer-conocido"
CORREO = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")
IP = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")


def dato_privado_en(texto, pol):
    """Motivo si una consulta que sale a la red lleva datos privados; None si no."""
    if CORREO.search(texto):
        return "un correo electrónico"
    if IP.search(texto):
        return "una dirección IP"
    fichero = pol.get("terminos_privados")
    if fichero:
        try:
            terminos = [t.strip().lower() for t in Path(os.path.expanduser(fichero)).read_text(encoding="utf-8").splitlines()]
        except OSError:
            terminos = []
        bajo = texto.lower()
        for t in terminos:
            if t and t in bajo:
                return "un término de la lista privada"
    return None
EJECUTA_PRUEBAS = re.compile(r"(^|[\s;&|(])(python3?\s+-m\s+(unittest|pytest)|pytest|cargo\s+test|npm\s+(run\s+)?test|"
                             r"go\s+test|bats|mvn\s+test|gradlew?\s+test)(\s|$)")


def carpetas_conocidas(raiz, estado):
    """Proyecto de Yema, su estado privado y lo que la persona declara en su configuración local."""
    dirs = [raiz, estado]
    local = raiz / ".claude/settings.local.json"
    try:
        dirs += [Path(os.path.expanduser(d)) for d in
                 json.loads(local.read_text()).get("permissions", {}).get("additionalDirectories", [])]
    except (OSError, ValueError):
        pass
    dirs += [Path(d) for d in os.environ.get("YEMA_CARPETAS", "").split(os.pathsep) if d]
    return [Path(os.path.realpath(d)) for d in dirs]


def bases_de_lectura(raiz, estado, c):
    """Donde se puede leer: las carpetas conocidas y, con contrato, su raíz y lo que declare en ambito.lectura."""
    bases = carpetas_conocidas(raiz, estado)
    if c:
        r = Path(os.path.realpath(c["ambito"]["raiz"]))
        bases += [r] + [_real(x, r) for x in c["ambito"].get("lectura", [])]
    return bases


def fuera_de(rutas, bases):
    """Primera ruta que no cuelga de ninguna base; None si todas están dentro."""
    return next((r for r in rutas if not any(_dentro(r, b) for b in bases)), None)


GREP_CON_VALOR = {"-A", "-B", "-C", "-m", "-e", "-f", "--regexp", "--file", "--max-count", "--context",
                  "--after-context", "--before-context", "--include", "--exclude", "--exclude-dir", "--label"}


def _argumentos_ruta(toks):
    """Los argumentos de un lector que son rutas. En grep, el patrón no es una ruta (y -f sí lo es)."""
    if toks[0] != "grep":
        return [t for t in toks[1:] if not t.startswith("-")]
    rutas, sueltos, patron_en_opcion, i = [], [], False, 1
    while i < len(toks):
        t = toks[i]
        if t in GREP_CON_VALOR and i + 1 < len(toks):
            patron_en_opcion |= t in ("-e", "--regexp", "-f", "--file")
            if t in ("-f", "--file"):
                rutas.append(toks[i + 1])
            i += 2
            continue
        if t.startswith(("--regexp=", "--file=")):
            patron_en_opcion = True
            if t.startswith("--file="):
                rutas.append(t.split("=", 1)[1])
        elif not t.startswith("-"):
            sueltos.append(t)
        i += 1
    return rutas + (sueltos if patron_en_opcion else sueltos[1:])


def _tramos(cmd, cwd):
    """(tokens, carpeta en la que corre) de cada tramo de una lectura; cada cd cambia la carpeta.

    ValueError si un tramo es ilegible."""
    actual = cwd
    if not _peligroso(cmd):  # una orden simple: si lleva | o &&, van entre comillas
        yield shlex.split(cmd), actual
        return
    for parte in cmd.split("&&"):
        for tramo in parte.split("|"):
            toks = shlex.split(tramo.strip())
            if toks and toks[0] == "cd" and len(toks) == 2:
                actual = str(_real(toks[1], actual))
            yield toks, actual


def rutas_de_lectura(cmd, cwd):
    """Rutas que toca una lectura (argumentos, destinos de cd y el directorio de trabajo)."""
    rutas = []
    try:
        for toks, actual in _tramos(cmd, cwd):
            if not toks:
                continue
            if toks[0] == "cd" and len(toks) == 2:
                rutas.append(Path(actual))
                continue
            args = [x for t in _argumentos_ruta(toks) for x in _llaves(t)]
            rutas += [_real(t, actual) for t in args] if args else [_real(actual, actual)]
            for t in args:  # un comodín se juzga también por lo que abriría (un enlace que sale, por ejemplo)
                if any(ch in t for ch in "*?["):
                    rutas += [Path(os.path.realpath(x)) for x in glob.glob(os.path.join(actual, os.path.expanduser(t)))]
    except ValueError:
        return None
    return rutas


def lectura_en_conocidas(cmd, cwd, raiz, estado):
    rutas = rutas_de_lectura(cmd, cwd)
    return rutas is not None and fuera_de(rutas, carpetas_conocidas(raiz, estado)) is None


ENLACES_MAX = 200000


def enlace_que_sale(carpeta, bases):
    """Primer enlace simbólico bajo `carpeta` que apunta fuera de las bases (una lectura que sigue
    enlaces saldría por él); None si ninguno. Un árbol demasiado grande cuenta como si saliera."""
    pendientes, vistos = [Path(carpeta)], 0
    while pendientes:
        try:
            entradas = list(os.scandir(pendientes.pop()))
        except OSError:
            continue
        for e in entradas:
            vistos += 1
            if vistos > ENLACES_MAX:
                return Path(carpeta)
            if e.is_symlink():
                if fuera_de([Path(os.path.realpath(e.path))], bases):
                    return Path(e.path)
            elif e.is_dir(follow_symlinks=False):
                pendientes.append(Path(e.path))
    return None


def _sigue_enlaces(toks):
    """True si el lector recorre carpetas siguiendo enlaces simbólicos (grep -R, diff -r)."""
    corta = [a for a in toks[1:] if a.startswith("-") and not a.startswith("--")]
    if toks[0] == "grep":
        return "--dereference-recursive" in toks or any("R" in a for a in corta)
    if toks[0] == "diff":
        return "--recursive" in toks or any("r" in a for a in corta)
    return False


def lectura_bash_fuera(cmd, cwd, bases):
    """Motivo si una lectura por Bash toca algo fuera de las bases (también por un enlace que
    siga al recorrer carpetas); None si todo está dentro."""
    rutas = rutas_de_lectura(cmd, cwd)
    if rutas is None:
        return "orden ilegible"
    fuera = fuera_de(rutas, bases)
    if fuera:
        return f"lectura fuera del ámbito y de las carpetas conocidas: {fuera}"
    for toks, actual in _tramos(cmd, cwd):
        if toks and _sigue_enlaces(toks):
            for a in _argumentos_ruta(toks) or ["."]:
                r = _real(a, actual)
                enlace = r.is_dir() and enlace_que_sale(r, bases)
                if enlace:
                    return f"lectura fuera del ámbito: {enlace} es un enlace que sale (o el árbol es demasiado grande)"
    return None


GLOB_SALE = re.compile(r"(^|[/{,])\.\.([/},]|$)|[{,][/~]")


def glob_fuera(patron, carpeta, bases):
    """Motivo si el patrón de Glob abarca algo fuera de las bases; None si no."""
    if GLOB_SALE.search(patron):
        return f"lectura fuera del ámbito: el patrón {patron!r} sale de la carpeta con '..' o una alternativa absoluta"
    fijo = []
    for parte in patron.split("/"):
        if any(ch in parte for ch in "*?[{"):
            break
        fijo.append(parte)
    prefijo = "/".join(fijo) or ("/" if patron.startswith("/") else ".")
    fuera = fuera_de([_real(prefijo, carpeta)], bases)
    return f"lectura fuera del ámbito y de las carpetas conocidas: {fuera}" if fuera else None


def lectura_encadenada(cmd, cwd, pol, raiz=None):
    """True si `cmd` es una cadena de lectores inertes unidos por && o |, con cd entre medias.

    Cada cd cambia el directorio con el que se resuelven (y se vetan) las rutas siguientes."""
    if any(ch in SEPARADORES_LECTURA for ch in _sin_comillas_simples(cmd)) or "||" in cmd:
        return False
    if "&" in cmd.replace("&&", ""):
        return False
    actual = cwd
    for parte in cmd.split("&&"):
        tramos = parte.split("|")
        for i, tramo in enumerate(tramos):
            tramo = tramo.strip()
            try:
                toks = shlex.split(tramo)
            except ValueError:
                return False
            if not toks:
                return False
            if toks[0] == "cd":
                if len(toks) != 2 or len(tramos) > 1:
                    return False
                actual = str(_real(toks[1], actual))
                continue
            if lector_inerte(tramo, actual, pol):
                continue
            args = orden_de_gobierno(tramo, raiz, actual) if raiz is not None else None
            if args and args[0] in GOBIERNO_LIBRE:
                continue
            return False
    return True


def ruta_de_borrador(estado, cid):
    """Fichero del borrador con ese id: por nombre o, si no, por el id que lleva dentro."""
    carpeta = Path(estado) / "contratos/borradores"
    directo = carpeta / f"{cid}.json"
    if directo.exists():
        return directo
    for f in sorted(carpeta.glob("*.json")):
        try:
            if json.loads(f.read_text(encoding="utf-8")).get("id") == cid:
                return f
        except (OSError, ValueError):
            continue
    return None


def _contrato_de_gobierno(estado, cid, huella8=None):
    """El contrato con ese id. Con huella, la versión que casa: la activa o una enmienda en borradores."""
    if not cid or "/" in cid:
        return None
    candidatos = []
    ruta = Path(estado) / "contratos" / f"{cid}.json"
    if ruta.exists():
        candidatos.append(contrato.cargar(ruta))
    borrador = ruta_de_borrador(estado, cid)
    if borrador:
        candidatos.append(contrato.cargar(borrador))
    if huella8:
        return next((c for c in candidatos if contrato.huella(c)[:8] == huella8), None)
    return candidatos[0] if candidatos else None


def decidir_gobierno(args, ev, estado):
    sub = args[0] if args else ""
    if sub in GOBIERNO_LIBRE:
        return True, "", "gobierno"
    if sub == "transicion" and len(args) > 2 and args[2] in TRANSICIONES_LIBRES:
        return True, "", "gobierno"
    if sub == "aprobar" and len(args) >= 3:
        if ev.get("permission_mode") in MODOS_SIN_PREGUNTA:
            return False, (f"aprobar exige que la persona conteste un diálogo; el modo "
                           f"{ev.get('permission_mode')} no pregunta. Cambia a modo normal."), "gobierno"
        c = _contrato_de_gobierno(estado, args[1], args[2]) or _contrato_de_gobierno(estado, args[1])
        if c is None:
            return False, f"no encuentro el contrato {args[1]}", "gobierno"
        if contrato.huella(c)[:8] != args[2]:
            return False, "la huella no casa con el contrato: alguien lo cambió después de enseñártelo", "gobierno"
        return PREGUNTAR, "Yema pide aprobar y activar este contrato:\n" + contrato.resumen(c), "gobierno"
    return False, "esa orden de gobierno es de la persona (aprobar con diálogo o en su terminal)", "gobierno"


def efecto_de(herramienta, entrada):
    if herramienta in INTERNAS:
        return "interno"
    if herramienta in LECTURA:
        return "leer"
    if herramienta in ESCRITURA:
        return "escribir"
    if herramienta in RED:
        return "red"
    if herramienta in DELEGACION:
        return "delegar"
    if herramienta == "Bash":
        return "bash"
    if herramienta.startswith("mcp__savia-vaults__"):
        return "escribir-cupula" if herramienta.split("__")[-1] in CUPULA_ESCRITURA else "leer"
    return None


def _ruta_de(entrada):
    return entrada.get("file_path") or entrada.get("notebook_path") or entrada.get("path")


QUE_HACER = (
    ("lectura fuera del ámbito", "lee dentro del ámbito o de las carpetas conocidas; si hace falta otra carpeta, propón una enmienda que la declare en ambito.lectura o pide a la persona que la añada a additionalDirectories."),
    ("orden fuera del ámbito", "lánzala desde la carpeta del contrato: «cd <raíz del contrato> && <orden>» (un cd y una orden simple)."),
    ("datos privados", "reformula la consulta en términos genéricos, sin nombres, correos, IP ni datos del proyecto."),
    ("ejecutar pruebas sin contrato", "usa «yema prueba <carpeta> -- <orden>» (copia aislada, sin red ni hogar; admite --parche)."),
    ("contrato no vigente", "propón un contrato (skill contrato) o pide a la persona que reanude el que hay."),
    ("sin contrato", "si ya tienes el contenido, guárdalo en tu memoria (~/.yema/memoria/, zona libre) para no perderlo; después propón un contrato (skill contrato) y pide su aprobación."),
    ("zona protegida", "eso solo lo cambia una persona; si hace falta, díselo con el porqué."),
    ("lectura vetada", "no lo leas; si de verdad lo necesitas, pide a la persona solo el dato."),
    ("orden compuesta", "pártela en órdenes simples, una por llamada."),
    ("push forzado", "no se hace nunca; si el remoto está mal, cuéntaselo a la persona."),
    ("git -c", "no se hace nunca; usa la configuración que ya tiene el repo."),
    ("orden ilegible", "revisa las comillas y vuelve a escribirla."),
    ("orden no listada", "usa una orden listada en el contrato o propón una enmienda que la añada."),
    ("efecto prohibido", "no se hace en este contrato; si es imprescindible, plantéalo a la persona como decisión aparte."),
    ("delegar no está concedido", "no busques otro rodeo: lee y comprueba tú las fuentes antes de citarlas."),
    ("efecto no concedido", "propón una enmienda que conceda ese efecto, explicando por qué hace falta."),
    ("test preexistente", "si el código está mal, arregla el código; si el test está mal, propón una enmienda que lo liste en ambito.pruebas_editables."),
    ("fuera del ámbito", "trabaja dentro del ámbito o propón una enmienda que lo amplíe."),
    ("ruta no concedida", "trabaja en las rutas concedidas o propón una enmienda que añada esa."),
    ("cúpula", "indica una cúpula permitida en el parámetro «vault» (las sin contrato: las de cupulas_lectura de la política) o pide un contrato que la nombre."),
    ("herramienta desconocida", "usa otra herramienta: esta no está clasificada en la puerta."),
    ("presupuesto", "cierra lo que tengas, deja checkpoint y propón una enmienda con más presupuesto."),
    ("orden de gobierno", "enseña el resumen del contrato a la persona y lanza «yema aprobar <id> <huella>»."),
    ("huella", "vuelve a enseñar el contrato (yema resumen) y pide la aprobación con la huella nueva."),
    ("modo", "pide a la persona que cambie a modo normal o que apruebe en su terminal."),
    ("Yema no ejecuta", "eso es de la persona; si hace falta, díselo."),
)


def con_que_hacer(motivo):
    if "Qué hacer:" in motivo:
        return motivo
    for clave, consejo in QUE_HACER:
        if clave in motivo:
            return f"{motivo}. Qué hacer: {consejo}"
    return f"{motivo}. Qué hacer: detente y cuéntaselo a la persona."


CD_Y_ORDEN = re.compile(r"\s*cd\s+([^\s;&|`$()<>\\]+)\s*&&\s*(.+)", re.S)


def _separar_cd(entrada, cwd):
    """«cd <carpeta> && <orden simple>» se juzga como la orden ejecutada en esa carpeta.

    Una sesión abierta fuera del ámbito (por ejemplo, en el repo de Yema) no podría
    lanzar nada en el proyecto del contrato sin esta forma. Solo un cd y una orden simple;
    cualquier otra composición sigue rechazándose entera.
    """
    m = CD_Y_ORDEN.fullmatch(entrada.get("command", ""))
    if not m or any(ch in METACARACTERES for ch in sin_coautor(m.group(2))):
        return cwd, entrada
    nuevo = os.path.realpath(os.path.join(cwd, os.path.expanduser(m.group(1))))
    return nuevo, {**entrada, "command": m.group(2).strip()}


def envoltorio(ev, raiz, ahora=None):
    """La orden concedida, reescrita para que corra bajo nucleo/aislar.py con el ámbito del contrato.

    La puerta juzga la orden, no lo que hace por dentro: el kernel (Landlock) acota lo que lee y
    escribe. Se conserva el «cd <carpeta> &&» delante; un tubo a filtros o un heredoc citado quedan
    detrás y alimentan o filtran a la orden aislada. None si no hay contrato vigente o no es Bash.
    """
    if ev.get("tool_name") != "Bash":
        return None
    c, _ = activo(Path(os.path.realpath(raiz)), _politica(Path(raiz)), ahora or datetime.now(timezone.utc))
    if c is None:
        return None
    cmd = (ev.get("tool_input") or {}).get("command", "")
    m = CD_Y_ORDEN.fullmatch(cmd)
    if m and not any(ch in METACARACTERES for ch in m.group(2)):
        return f"cd {m.group(1)} && " + aislar.prefijo(raiz, c) + m.group(2).strip()
    return aislar.prefijo(raiz, c) + cmd.lstrip()


HEREDOC_CITADO = re.compile(r"(?P<orden>[^\n<]+?)\s*<<-?\s*(?P<q>['\"])(?P<tag>\w+)(?P=q)\n.*\n(?P=tag)\s*", re.S)
FILTROS = {"head", "tail", "grep", "wc"}


def _partir_tubos(cmd):
    """Partes separadas por «|» fuera de comillas; None si hay «||» o comillas sin cerrar."""
    partes, actual, estado, i = [], "", "normal", 0
    while i < len(cmd):
        ch = cmd[i]
        if estado == "normal" and ch == "|":
            if cmd[i:i + 2] == "||" or (i and cmd[i - 1] == "|"):
                return None
            partes.append(actual)
            actual, i = "", i + 1
            continue
        if estado == "normal" and ch in "'\"":
            estado = "simple" if ch == "'" else "doble"
        elif estado == "simple" and ch == "'" or estado == "doble" and ch == '"':
            estado = "normal"
        actual += ch
        i += 1
    return None if estado != "normal" else partes + [actual]


def _quitar_filtros_y_heredoc(entrada, cwd, pol):
    """«orden | head…» y «intérprete <<'FIN' … FIN» se juzgan por la orden de cabeza.

    Los filtros (head, tail, grep, wc) son lectores inertes: no ejecutan ni escriben. Un heredoc
    citado no expande nada y solo alimenta la entrada estándar de la orden, que el contrato ya
    concede. Lo demás (tubos hacia otra cosa, heredoc sin citar, algo detrás) no se toca, y
    tampoco un filtro que abra ficheros fuera de la carpeta en la que corre la orden.
    """
    cmd = entrada.get("command", "")
    m = HEREDOC_CITADO.fullmatch(cmd)
    if m:
        lineas = cmd.rstrip().split("\n")[1:-1]
        if any(l.strip("\t") == m.group("tag") for l in lineas):
            return entrada  # bash cerraría antes y ejecutaría lo de detrás
        return {**entrada, "command": m.group("orden").strip()}
    partes = _partir_tubos(cmd)
    if not partes or len(partes) < 2:
        return entrada
    for filtro in partes[1:]:
        f = filtro.strip()
        if not f or f.split()[0] not in FILTROS or not lector_inerte(f, cwd, pol):
            return entrada
        rutas = rutas_de_lectura(f, cwd)
        if rutas is None or fuera_de(rutas, [Path(os.path.realpath(cwd))]):
            return entrada
    return {**entrada, "command": sin_redireccion_inocua(partes[0].strip()).strip()}


def decidir(ev, raiz, ahora=None):
    """(permitido, motivo, efecto); cada rechazo dice qué hacer."""
    ok, motivo, efecto = _decidir(ev, raiz, ahora)
    if ok is False:
        motivo = con_que_hacer(motivo)
    return ok, redactar(motivo), efecto


def _decidir(ev, raiz, ahora=None):
    ahora = ahora or datetime.now(timezone.utc)
    raiz = Path(os.path.realpath(raiz))
    pol = _politica(raiz)
    estado = estado_de(raiz, pol)
    herr, entrada = ev.get("tool_name", ""), ev.get("tool_input") or {}
    cwd = ev.get("cwd") or os.getcwd()
    if herr == "Bash":
        cwd, entrada = _separar_cd(entrada, cwd)
        entrada = _quitar_filtros_y_heredoc(entrada, cwd, _politica(raiz))
    efecto = efecto_de(herr, entrada)
    if efecto is None:
        return False, f"herramienta desconocida: {herr}", None
    if efecto == "interno":
        return True, "", efecto
    if efecto == "bash":
        args = orden_de_gobierno(entrada.get("command", ""), raiz, cwd)
        if args is not None:
            return decidir_gobierno(args, ev, estado)  # sin cargar el contrato: suspender siempre funciona
    c, motivo_c = activo(raiz, pol, ahora)
    if efecto == "bash":
        # Leer también está acotado: carpetas conocidas y, con contrato, su ámbito y ambito.lectura.
        lectura = sin_redireccion_inocua(entrada.get("command", ""))
        conocidas, bases = carpetas_conocidas(raiz, estado), bases_de_lectura(raiz, estado, c)
        if grep_recursivo_en_ambito(lectura, cwd, pol, conocidas, estado) and not lectura_bash_fuera(lectura, cwd, conocidas):
            return True, "", LECTURA_CONOCIDA  # leer es libre en carpetas conocidas, también recursivo
        if grep_recursivo_en_ambito(lectura, cwd, pol, bases, estado) and not lectura_bash_fuera(lectura, cwd, bases):
            return True, "", "leer"
        if lector_inerte(lectura, cwd, pol) or lectura_encadenada(lectura, cwd, pol, raiz):
            fuera = lectura_bash_fuera(lectura, cwd, bases)
            if fuera:
                return False, fuera, "leer"
            return True, "", LECTURA_CONOCIDA if lectura_en_conocidas(lectura, cwd, raiz, estado) else "leer"
        if lector_inerte(lectura, cwd, pol, recursivo=True):
            return False, (lectura_bash_fuera(lectura, cwd, bases)
                           or "lectura vetada: la búsqueda abarca el estado privado o algo vetado; acota la carpeta"), "leer"
        if mkdir_en_zona_libre(entrada.get("command", ""), cwd, estado, pol):
            return True, "", "escribir"
        if EJECUTA_PRUEBAS.search(entrada.get("command", "")) and c is None:
            return False, "ejecutar pruebas sin contrato se hace en una copia aislada", "ejecutar"
        if any(ch in METACARACTERES for ch in sin_coautor(entrada.get("command", ""))):
            return False, "orden compuesta, con redirección o sustitución: pártela en órdenes simples", "bash"
    ruta = _ruta_de(entrada)
    real = _real(ruta, cwd) if ruta else None

    if efecto == "leer" and herr.startswith("mcp__"):
        if herr.split("__")[-1] in CUPULA_METADATOS:
            return True, "", LECTURA_CONOCIDA  # solo nombres y niveles, ningún contenido
        # Sin cúpula explícita el servidor asume N2: Yema razona en la nube y no la lee.
        permitidas = {n for n in [*pol.get("cupulas_lectura", []), *(c or {}).get("contexto", {}).get("cupulas", [])] if not str(n).startswith("nivel:")}
        if cupula_de(entrada) not in permitidas and not legible_por_nivel(pol, cupula_de(entrada)):
            return False, f"cúpula no permitida o sin indicar: {cupula_de(entrada)!r}", efecto
        alto = nivel_alto_en_lectura(pol, cupula_de(entrada), entrada.get("path"))
        if alto:
            return False, alto, efecto
        return True, "", LECTURA_CONOCIDA
    if efecto == "leer":
        if real and _vetada(real, pol):
            return False, f"lectura vetada por la política: {real}", efecto
        objetivo, bases = real or Path(os.path.realpath(cwd)), bases_de_lectura(raiz, estado, c)
        fuera = fuera_de([objetivo], bases)
        if fuera:
            return False, f"lectura fuera del ámbito y de las carpetas conocidas: {fuera}", efecto
        if herr == "Glob":
            motivo = glob_fuera(str(entrada.get("pattern", "")), objetivo, bases)
            if motivo:
                return False, motivo, efecto
        if herr == "Grep":
            dentro = _vetada_dentro(objetivo, pol, estado)
            if dentro:
                return False, f"lectura vetada: la búsqueda abarca {dentro}; acota «path» a otra carpeta", efecto
            enlace = objetivo.is_dir() and enlace_que_sale(objetivo, bases)
            if enlace:
                return False, f"lectura fuera del ámbito: {enlace} es un enlace que sale (o el árbol es demasiado grande); acota «path»", efecto
        return True, "", efecto

    if efecto == "escribir":
        if real is None:
            return False, "escritura sin ruta", efecto
        if _dentro(real, estado):
            rel = str(real.relative_to(estado))
            if _coincide(rel, pol.get("zonas_libres", [])):
                return True, "", efecto
            return False, f"zona protegida de Yema: {rel} (solo la cambia una persona)", efecto
        if _toca_protegida(real, raiz, estado, pol):
            return False, f"zona protegida de Yema: {real.relative_to(raiz)} (solo la cambia una persona)", efecto

    if c is None:
        if efecto in pol.get("efectos_sin_contrato", []) and efecto != "bash":
            return True, "", efecto
        return False, f"{motivo_c}; sin contrato solo: {pol.get('efectos_sin_contrato', [])}", efecto

    a, amb = c["autoridad"], c["ambito"]
    base = Path(os.path.realpath(amb["raiz"]))
    if efecto == "bash":
        efecto, norm, rutas = clasificar_orden(entrada.get("command", ""))
        if efecto is None:
            return False, norm, "bash"
        if any(_toca_protegida(_real(t, cwd), raiz, estado, pol) for t in norm[1:] if "/" in t or t.endswith(".py")):
            return False, "Yema no ejecuta su propio núcleo ni toca su gobierno desde una orden", efecto
        for r in rutas + [cwd]:
            if not _dentro(_real(r, cwd), base):
                return False, f"orden fuera del ámbito del contrato: {r}", efecto  # pista en QUE_HACER
        if not any(_orden_casa(norm, o.split()) for o in a.get("ordenes", [])):
            return False, f"orden no listada en el contrato: {' '.join(norm[:3])}", efecto
        cambiado = script_cambiado(norm, cwd, base, a.get("scripts", {}))
        if cambiado:
            return False, f"el script {cambiado} cambió desde la aprobación: su huella no casa con la del contrato", efecto
    if efecto == "red" and herr in RED:
        privado = dato_privado_en(" ".join(str(entrada.get(k, "")) for k in ("query", "url", "prompt")), pol)
        if privado:
            return False, f"la consulta a la red lleva datos privados ({privado})", efecto
    if efecto == "escribir-cupula" and cupula_de(entrada) not in c.get("contexto", {}).get("cupulas", []):
        return False, f"cúpula no nombrada en el contrato para escribir: {cupula_de(entrada)!r}", efecto
    if efecto == "delegar" and "delegar" not in a.get("efectos", []):
        return False, "delegar no está concedido: hazlo tú misma (WebFetch para leer páginas, Read y Grep para ficheros)", efecto
    if efecto in a.get("prohibidos", []):
        return False, f"efecto prohibido por el contrato: {efecto}", efecto
    if efecto not in a.get("efectos", []):
        return False, f"efecto no concedido por el contrato: {efecto}", efecto
    if efecto == "escribir":
        if not _dentro(real, base):
            return False, f"escritura fuera del ámbito: {real}", efecto
        rel = str(real.relative_to(base))
        if _coincide(rel, amb.get("vetadas", [])) or not _coincide(rel, amb.get("escritura", [])):
            return False, f"ruta no concedida por el contrato: {rel}", efecto
        if real.exists() and _coincide(rel, amb.get("pruebas", [])) and not _coincide(rel, amb.get("pruebas_editables", [])):
            return False, f"test preexistente: {rel} no se cambia para que algo pase", efecto
    return True, "", efecto


def efectos_usados(registro):
    return sum(1 for x in evidencia.leer(registro)
               if x.get("permitido") is True and x.get("efecto") not in ("leer", "interno", "gobierno", LECTURA_CONOCIDA))


def tiempo_agotado(c, ahora):
    """True si pasó recursos.minutos_max desde la última activación."""
    minutos = c.get("recursos", {}).get("minutos_max")
    activaciones = [h["fecha"] for h in c.get("historial", []) if h.get("a") == "activo"]
    if not minutos or not activaciones:
        return False
    desde = datetime.fromisoformat(activaciones[-1])
    return ahora > desde + timedelta(minutes=minutos)


GIT_CONSULTAS = {"status", "log", "show", "diff", "rev-list", "merge-base", "rev-parse", "ls-files", "blame", "describe"}
BRANCH_LISTAR = {"-a", "-r", "-v", "-vv", "--list", "--show-current", "--all", "--remotes", "--merged", "--no-merged",
                 "--contains"}


def es_git_de_lectura(toks):
    """True si la orden git solo consulta (no cambia refs, índice, árbol ni configuración)."""
    if not toks or os.path.basename(toks[0]) != "git":
        return False
    i = 1
    while i < len(toks) and toks[i].startswith("-"):
        i += 2 if toks[i] == "-C" else 1
    resto = toks[i:]
    if not resto or any(t.startswith("--output") or t.startswith("--ext-diff") for t in resto):
        return False
    sub, args = resto[0], resto[1:]
    if sub in GIT_CONSULTAS:
        return True
    if sub == "branch":  # listar sí; un nombre suelto crearía una rama
        previo = None
        for a in args:
            if a not in BRANCH_LISTAR and previo not in ("--contains", "--merged", "--no-merged"):
                return False
            previo = a
        return True
    if sub == "remote":
        return all(a == "-v" for a in args)
    return False


def evaluar_y_registrar(ev, raiz, ahora=None):
    """decidir + presupuesto de efectos + recibo en el registro de evidencia."""
    ahora = ahora or datetime.now(timezone.utc)
    raiz = Path(os.path.realpath(raiz))
    ok, motivo, efecto = decidir(ev, raiz, ahora)
    c, _ = activo(raiz, _politica(raiz), ahora)
    cid = c["id"] if c else "sin-contrato"
    registro = estado_de(raiz, _politica(raiz)) / "evidencia" / f"{cid}.jsonl"
    material = efecto not in ("leer", "interno", LECTURA_CONOCIDA)
    if efecto == "git-local" and ev.get("tool_name") == "Bash":
        _, sin_cd = _separar_cd(ev.get("tool_input") or {}, ev.get("cwd") or os.getcwd())
        try:
            material = material and not es_git_de_lectura(shlex.split(sin_cd.get("command", "")))
        except ValueError:
            pass
    if ok is PREGUNTAR:
        args = orden_de_gobierno(ev.get("tool_input", {}).get("command", ""), raiz, ev.get("cwd") or os.getcwd())
        tickets = estado_de(raiz, _politica(raiz)) / "aprobaciones"
        tickets.mkdir(parents=True, exist_ok=True)
        (tickets / f"{args[1]}-{args[2]}.json").write_text(json.dumps({"ts": time.time()}))
    elif ok and material and c and efecto != "gobierno":
        usados = efectos_usados(registro)
        if usados >= c["recursos"].get("efectos_max", 0):
            ok, motivo = False, con_que_hacer(f"presupuesto de efectos agotado ({usados})")
        elif tiempo_agotado(c, ahora):
            ok, motivo = False, con_que_hacer(f"presupuesto de tiempo agotado ({c['recursos']['minutos_max']} min)")
    if material or not ok:
        evidencia.anotar(registro, {"contrato": cid, "version": c["version"] if c else None,
                                    "herramienta": ev.get("tool_name"), "efecto": efecto,
                                    "permitido": "preguntado" if ok is PREGUNTAR else ok,
                                    "motivo": motivo.splitlines()[0] if motivo else ""})
    return ok, motivo, efecto


def main():
    raiz = Path(os.environ.get("YEMA_RAIZ") or Path(__file__).resolve().parent.parent)
    try:
        ev = json.loads(sys.stdin.read())
        ok, motivo, efecto = evaluar_y_registrar(ev, raiz)
        # Lo que la puerta deja ejecutar corre aislado por el kernel: ella no ve dentro del proceso.
        aislada = envoltorio(ev, raiz) if ok and efecto == "ejecutar" else None
    except Exception as e:  # falla cerrado
        print(f"YEMA: puerta en error, bloqueo: {e}", file=sys.stderr)
        return 2
    if ok is PREGUNTAR:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "ask",
                                                 "permissionDecisionReason": motivo}}, ensure_ascii=False))
        return 0
    if ok and efecto not in ("leer", "interno"):
        # El contrato es el permiso: lo concedido no se vuelve a preguntar paso a paso.
        salida = {"hookEventName": "PreToolUse", "permissionDecision": "allow",
                  "permissionDecisionReason": f"Yema: {efecto} concedido"}
        if efecto == "ejecutar":
            if not aislada:
                print("YEMA: puerta en error, bloqueo: no sé aislar esta orden", file=sys.stderr)
                return 2
            salida["updatedInput"] = {**(ev.get("tool_input") or {}), "command": aislada}
            salida["permissionDecisionReason"] += " (aislado por el kernel: solo el ámbito del contrato)"
        print(json.dumps({"hookSpecificOutput": salida}, ensure_ascii=False))
        return 0
    if not ok:
        print(f"YEMA: {motivo}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
