"""Combinaciones de efectos prohibidas (SE-461 de Savia, S1 y S2): validación al aprobar."""
import contextlib
import io
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from apoyo_test import AHORA, RAIZ, Entorno, base, politica  # noqa: E402
from nucleo import composicion, contrato, yema  # noqa: E402

# Una prueba estática por entrada de la tabla: lo que un contrato concede para caer en ella.
CASOS = {
    "COMP-CUPULA-PUBLICAR": {"efectos": ["leer", "git-remoto"], "cupulas": ["Interna"]},
    "COMP-CUPULA-RED": {"efectos": ["leer", "red"], "cupulas": ["Interna"]},
    "COMP-RUTAS-EJECUTADAS": {"efectos": ["leer", "escribir", "git-remoto"], "escritura": [".github/workflows/*"]},
}


def sin_caso(tabla, casos):
    return [r["id"] for r in tabla if r["id"] not in casos]


class Composicion(Entorno):
    def setUp(self):
        super().setUp()
        registro = Path(self.tmp.name) / "domes.json"
        registro.write_text(json.dumps({"domes": {
            n: {"confidentiality": nivel} for n, nivel in (
                ("Publica", "N1"), ("Interna", "N2"), ("Proyecto", "N4b"),
                ("savia-docs", "N2"), ("SaviaDomains", "N1"))}}))
        self.pol = {**politica(), "registro_cupulas": str(registro)}

    def contrato(self, efectos, cupulas=None, escritura=None, visibilidad=None, aceptadas=None):
        c = base(self.trabajo)
        c["autoridad"]["efectos"] = list(efectos)
        c["autoridad"]["prohibidos"] = []
        if escritura is not None:
            c["ambito"]["escritura"] = list(escritura)
        ctx = {}
        if cupulas is not None:
            ctx["cupulas"] = cupulas
        if visibilidad is not None:
            ctx["repo_visibilidad"] = visibilidad
        c["contexto"] = ctx
        if aceptadas is not None:
            c["composiciones_aceptadas"] = aceptadas
        return c

    def aprobar(self, c, pol=None):
        return contrato.transicion(c, "aprobado", "operadora", "ok", pol or self.pol, AHORA)

    def rechazado(self, c, rid, pol=None):
        n, err = self.aprobar(c, pol)
        self.assertIsNotNone(err, f"se aprobó un contrato que cae en {rid}")
        self.assertIn(rid, err)
        self.assertEqual(n["estado"], "en_revision")
        return err

    def aprobado(self, c):
        n, err = self.aprobar(c)
        self.assertIsNone(err, err)
        return n


class TestTabla(unittest.TestCase):
    def test_cada_entrada_tiene_prueba_estatica(self):
        tabla = composicion.tabla()
        self.assertGreaterEqual(len(tabla), 3)
        self.assertEqual(sin_caso(tabla, CASOS), [])
        for r in tabla:
            self.assertTrue(r["motivo"].strip())

    def test_una_entrada_sin_prueba_hace_fallar_la_comprobacion(self):
        tabla = composicion.tabla() + [{"id": "COMP-NUEVA", "efectos": [["red"]], "motivo": "x"}]
        self.assertEqual(sin_caso(tabla, CASOS), ["COMP-NUEVA"])


class TestEstatica(Composicion):
    def test_cada_caso_se_rechaza_con_id_y_motivo(self):
        motivos = {r["id"]: r["motivo"] for r in composicion.tabla()}
        for rid, caso in CASOS.items():
            with self.subTest(rid):
                self.assertIn(motivos[rid], self.rechazado(self.contrato(**caso), rid))

    def test_repositorio_privado_no_aplica_la_publicacion(self):
        self.aprobado(self.contrato(**CASOS["COMP-CUPULA-PUBLICAR"], visibilidad="privado"))

    def test_visibilidad_ausente_o_ininteligible_es_publica(self):
        for v in (None, "", "Privado?", "interno", ["privado"], True):
            with self.subTest(v=v):
                self.rechazado(self.contrato(**CASOS["COMP-CUPULA-PUBLICAR"], visibilidad=v),
                               "COMP-CUPULA-PUBLICAR")

    def test_el_resumen_avisa_de_que_el_repositorio_se_declara_privado(self):
        privado = self.contrato(**CASOS["COMP-CUPULA-PUBLICAR"], visibilidad="privado")
        self.assertIn("declarado privado", contrato.resumen(privado))
        self.assertNotIn("declarado privado", contrato.resumen(self.contrato(**CASOS["COMP-CUPULA-PUBLICAR"])))

    def test_publicar_cuenta_igual_que_git_remoto(self):
        self.rechazado(self.contrato(["leer", "publicar"], cupulas=["Interna"]), "COMP-CUPULA-PUBLICAR")

    def test_privado_no_libra_de_la_red(self):
        self.rechazado(self.contrato(["leer", "red"], cupulas=["Interna"], visibilidad="privado"),
                       "COMP-CUPULA-RED")

    def test_niveles_de_cupula(self):
        self.aprobado(self.contrato(["leer", "red", "git-remoto"], cupulas=["Publica"]))
        self.rechazado(self.contrato(["leer", "red"], cupulas=["Publica", "Proyecto"]), "COMP-CUPULA-RED")

    def test_cupula_de_nivel_desconocido_se_trata_como_sensible(self):
        self.rechazado(self.contrato(["leer", "red"], cupulas=["NoRegistrada"]), "COMP-CUPULA-RED")
        self.rechazado(self.contrato(["leer", "red"], cupulas=["Publica"]), "COMP-CUPULA-RED", politica())

    def test_cupulas_mal_escritas_se_rechazan(self):
        for mal in ("Interna", [1], {"Publica": 1}):
            with self.subTest(mal=mal):
                _, err = self.aprobar(self.contrato(["leer", "red"], cupulas=mal))
                self.assertIn("contexto.cupulas", err or "")

    def test_rutas_que_alcanzan_lo_que_otro_ejecuta(self):
        efectos = ["leer", "escribir", "git-remoto"]
        for g in (".github/workflows/*", ".github/*", "*", "*.yml", ".githooks/*", ".husky/*", ".git?ub/*"):
            with self.subTest(g=g):
                self.rechazado(self.contrato(efectos, escritura=["docs/*", g]), "COMP-RUTAS-EJECUTADAS")

    def test_rutas_sin_relacion_no_se_rechazan(self):
        efectos = ["leer", "escribir", "git-remoto"]
        self.aprobado(self.contrato(efectos, escritura=["src/*", "docs/*", "*.md", "crates/*/src/*.test.rs"]))
        c = self.contrato(efectos, escritura=["*"])
        c["ambito"]["vetadas"] = [".github/*", ".gitlab-ci.yml", "azure-pipelines*", ".githooks/*",
                                  ".husky/*", ".git/*"]
        self.aprobado(c)

    def test_escribir_rutas_ejecutadas_sin_remoto_no_se_rechaza(self):
        self.aprobado(self.contrato(["leer", "escribir"], escritura=[".github/workflows/*"]))

    def test_tabla_ilegible_o_vacia_cierra(self):
        for texto in ("{", '{"composiciones": []}', '{"composiciones": [{"id": "X"}]}',
                      '{"composiciones": [{"id": "X", "motivo": "m", "efectos": [["rde"]]}]}',
                      '{"composiciones": [{"id": "X", "motivo": "m", "efectos": [["red"]], "si": {"typo": 1}}]}'):
            with self.subTest(texto=texto):
                mala = Path(self.tmp.name) / "composiciones.json"
                mala.write_text(texto)
                with mock.patch.object(composicion, "TABLA", mala):
                    _, err = self.aprobar(base(self.trabajo))
                self.assertIn("tabla de composiciones", err or "")

    def test_los_ejemplos_del_repositorio_se_pueden_aprobar(self):
        for ruta in sorted((RAIZ / "ejemplos").glob("contrato-*.json")):
            with self.subTest(ruta.name):
                c = {**contrato.cargar(ruta), "estado": "en_revision"}
                self.aprobado(c)

    def test_validar_avisa_antes_de_pedir_la_aprobacion(self):
        (self.yema / "gobierno/politica.json").write_text(json.dumps(self.pol))
        ruta = Path(self.tmp.name) / "b.json"
        ruta.write_text(json.dumps(self.contrato(**CASOS["COMP-CUPULA-RED"])))
        salida = io.StringIO()
        with contextlib.redirect_stdout(salida):
            rc = yema.main(["validar", str(ruta)], raiz=self.yema)
        self.assertEqual(rc, 1)
        self.assertIn("COMP-CUPULA-RED", salida.getvalue())


class TestAceptacion(Composicion):
    ACEPTADA = [{"id": "COMP-CUPULA-PUBLICAR", "motivo": "solo se publican documentos ya públicos"}]

    def test_aceptada_se_aprueba_se_sella_y_se_muestra(self):
        c = self.aprobado(self.contrato(**CASOS["COMP-CUPULA-PUBLICAR"], aceptadas=self.ACEPTADA))
        for estado in ("aprovisionado", "activo"):
            c, err = contrato.transicion(c, estado, "operadora", "ok", self.pol, AHORA)
            self.assertIsNone(err, err)
        self.assertTrue(contrato.vigente(c, self.pol, AHORA)[0])
        texto = contrato.resumen(c)
        self.assertIn("COMP-CUPULA-PUBLICAR", texto)
        self.assertIn("solo se publican documentos ya públicos", texto)
        c["composiciones_aceptadas"] = [{**self.ACEPTADA[0], "motivo": "otro"}]
        ok, motivo = contrato.vigente(c, self.pol, AHORA)
        self.assertFalse(ok)
        self.assertIn("huella", motivo)

    def test_aceptar_una_no_acepta_las_demas(self):
        c = self.contrato(["leer", "red", "git-remoto"], cupulas=["Interna"], aceptadas=self.ACEPTADA)
        err = self.rechazado(c, "COMP-CUPULA-RED")
        self.assertNotIn("COMP-CUPULA-PUBLICAR", err)

    def test_declaraciones_invalidas(self):
        casos = ("si", [{"id": "COMP-CUPULA-PUBLICAR"}], [{"id": "COMP-CUPULA-PUBLICAR", "motivo": "  "}],
                 [{"id": "COMP-INVENTADA", "motivo": "x"}], ["COMP-CUPULA-PUBLICAR"])
        for mal in casos:
            with self.subTest(mal=mal):
                c = self.contrato(**CASOS["COMP-CUPULA-PUBLICAR"], aceptadas=mal)
                _, err = self.aprobar(c)
                self.assertIn("composiciones_aceptadas", err or "")
                contrato.resumen(c)  # enseñar un borrador mal escrito no revienta


if __name__ == "__main__":
    unittest.main()
