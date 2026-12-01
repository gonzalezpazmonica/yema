# Y-VI-1 · Cierre con oráculo congelado: postcondiciones ejecutadas, pin transitivo y evidencia anclada

| Campo | Valor |
|---|---|
| Estado | **PROPOSED** (pendiente de la persona; no autoriza tocar `nucleo/` ni `gobierno/`) |
| Oportunidad | VI-OP01 (referencia protegida) y VI-OP02 (resultado tipado) de la tesis de ejecución verificable, §15.2 |
| Repo y commit | Yema `origin/main` `0ab314c56dc1` (2026-10-30, #17). Todas las citas `fichero:línea` son de ese commit |
| Fuentes | Fase 1 VI: matriz AS-IS de Yema y Cortex, dictamen, corpus de mutantes; estudio CGHE (Y11, Y14, A5, A6) |
| Responsables | Criterio y aceptación: la persona. Ejecución: Yema, con otro contrato aprobado. Verificación: `yema prueba`, no la ejecutora |

## 1. Necesidad y evidencia AS-IS

Yema protege el criterio de **autoridad** (contrato y política, con huella y firma), pero no el criterio de **aceptación del trabajo**. Cinco huecos, todos comprobados leyendo el código:

1. **Las postcondiciones no se ejecutan nunca.** El esquema solo exige que cada una tenga `orden` o `comprobar` (`nucleo/contrato.py:108-112`). `transicion` cambia el estado y anota el historial sin ejecutar nada (`contrato.py:128-145`). La persona cierra sin resultado mecánico.
2. **El oráculo se puede cambiar por la vía de las órdenes.** La puerta impide editar con Edit/Write un test preexistente de `ambito.pruebas` (`nucleo/puerta.py:1027-1028`). Pero un test nuevo sí se puede escribir (`pruebas/test_odd.py:142`, `test_test_nuevo_si`), y una orden listada corre con escritura en toda la raíz (`nucleo/aislar.py:99`), así que puede reescribir un test existente sin pasar por esa regla.
3. **El pin de scripts no es transitivo.** `script_cambiado` (`puerta.py:310-323`) solo hashea el fichero invocado directamente (`contrato.py:54-59`). Los módulos que importa, la configuración y los datos que lee quedan sin huella.
4. **Las órdenes concedidas heredan red y entorno.** Landlock se crea con `net=0` (`aislar.py:109`): la red queda sin gestionar, es decir, permitida. El entorno se copia entero (`aislar.py:138`). Lo admite `README.md:158`. En cambio, `yema prueba` sí corre sin red ni entorno (`nucleo/aislado.py:63-68`: `--unshare-all --clearenv`).
5. **La cadena de evidencia no ancla la cola.** `evidencia.verificar` recorre desde el génesis (`nucleo/evidencia.py:32-41`). Si se cortan las últimas líneas, la cadena sale íntegra.

## 2. Hipótesis y explicaciones rivales

**Hipótesis.** Si la persona solo puede cerrar sobre un resultado que calcula un verificador ajeno a la ejecutora (oráculo congelado en la aprobación, ejecutado en `yema prueba`), bajan las falsas aceptaciones de los mutantes M02, M03, M04, M08 y M15. Además, ningún caso legítimo (M16) se rechaza.

**Explicaciones rivales:**
- **H5 de la tesis.** La revisión humana y los tests existentes ya bastan: en Yema el trabajo largo es todavía raro (`ROADMAP.md`, F1 en curso).
- **H3 del dictamen.** Los fallos materiales de la quema fueron de correspondencia entre la intención y el entorno, no de manipulación del oráculo. Esto puede no mejorar nada real.
- **Deferencia.** La persona acepta lo recomendado el 78,8 % de las veces (memoria L13, dato [S] de la fase 1). Un resultado `PASS` puede aumentar la confianza ciega en lugar de reducir errores.

## 3. Capacidades que se reutilizan (no hay runner nuevo)

| Pieza | Dónde | Uso en Y-VI-1 |
|---|---|---|
| `yema prueba` | `aislado.py:71-121`, `yema.py:204-217` | Ejecuta cada postcondición en una copia desechable con bwrap de root, sin red ni hogar, con tiempo y tamaño limitados. Es el verificador |
| Huella del contrato | `contrato.py:43-48` | Liga el resultado a la versión aprobada |
| Firma HMAC de la aprobación | `nucleo/firma.py:32-47` | Cubre también el manifiesto del oráculo |
| Pin de scripts | `puerta.py:310-323`, `contrato.py:99-107` | Se extiende al cierre transitivo declarado |
| Tests preexistentes intocables | `puerta.py:1027-1028`, `pruebas/test_odd.py:137` | Se mantiene. Y-VI-1 añade la detección al cierre |
| Cierre reservado a la persona | `puerta.py:83,729,741` | No cambia. `cerrado` sigue siendo una orden de gobierno de la persona |
| Evidencia encadenada | `evidencia.py:22-29` | Recibe el resultado tipado y el ancla de cola |
| Vocabularios de Savia | `codex_executor.py` (`unknown`, `RC0_NOT_VERIFIED`) y SE-453 (`clean/findings/unknown`) | Tabla de correspondencia. No se crea un vocabulario aparte |

## 4. Decisión

**Adaptar.** Lo único nuevo es una orden fina, `yema verificar <id>`, que encadena piezas que ya existen:

- **Adaptar `transicion validando→cerrado`.** Para cerrar hace falta un recibo de verificación vigente. Si alguna obligación no es PASS, solo se cierra con `--excepcion "<motivo>"` de la persona, que queda en la evidencia con el riesgo residual (tesis §5.5).
- **Adaptar la aprobación (`yema aprobar`, que corre la persona).** Calcula el **manifiesto del oráculo**, `{ruta: sha256}`. Cubre los ficheros que casan con `ambito.pruebas` y con un glob nuevo y opcional, `ambito.oraculo` (configuración, fixtures, conftest), más las importaciones locales de cada script de `autoridad.scripts`. Lo guarda en `autoridad.aprobacion.oraculo` y lo incluye en `firma._mensaje` solo cuando existe. Los contratos anteriores siguen verificando igual.
- **Adaptar `script_cambiado`.** Compara el cierre transitivo del script, no solo el fichero.
- **Adaptar `aislar.ejecutar`.** Si el contrato no concede `red`, gestiona la red TCP con Landlock ABI ≥ 4, sin reglas que la permitan, y lo enseña en el resumen. Pasa un entorno mínimo (`PATH`, `HOME`, `LANG`, `TMPDIR` y los nombres de `ambito.entorno`).
- **Adaptar `evidencia.verificar(ruta, ancla)`.** Cada transición y cada verificación guardan `{n, cola}` en el historial del contrato (zona protegida). Si la cadena es más corta o su línea `n` no casa, sale ROTA.

- **Referencia de confianza.** Es el contrato aprobado (huella y firma) más el manifiesto del oráculo. El productor puede proponer cambios al oráculo, pero solo una enmienda aprobada los vuelve vinculantes (`pruebas_editables`).
- **Verificador y frontera de confianza.** El verificador es la CLI de Yema más bwrap de root (`aislado.py:24-39`), sobre una copia que la ejecutora no puede tocar mientras corre. La base de confianza incluye `nucleo/`, Python, bwrap y el kernel. La ejecutora no elige ni el verificador ni las órdenes: salen del contrato aprobado.
- **Alternativa mínima.** Un aviso en `yema resumen` y en el cierre: «nadie ha ejecutado estas postcondiciones». Es la opción de abandono.

**Descartado:** un framework de pruebas paralelo, un juez LLM, firmas asimétricas y anclas externas (son de SE-499 en Savia y de F4 del roadmap).

## 5. Obligaciones y estados (reconciliados con los de Savia)

| Estado | Cuándo | Savia | ¿Deja cerrar? |
|---|---|---|---|
| PASS | La orden sale con rc 0 dentro de la caja y el manifiesto casa | `succeeded` / `clean` | Sí |
| FAIL | rc ≠ 0, o **oráculo alterado**: un hash del manifiesto no casa y la ruta no está en `pruebas_editables` | `failed` / `findings` | Solo con excepción |
| UNKNOWN | Tiempo agotado (rc 124, `aislado.py:114-117`) o salida que no se puede interpretar | `unknown` | Solo con excepción |
| ERROR | No hay bwrap de confianza, la carpeta es demasiado grande o falla la copia (`aislado.Rechazo`) | `unknown` (motivo) | Solo con excepción |
| NOT_RUN | Postcondición de tipo `comprobar` (prosa humana) o que necesita `.git` o red, que la caja no copia ni da (`aislado.py:16,66`) | `declarado` | Con la confirmación explícita de la persona |
| STALE | El recibo es de otra huella, de otro manifiesto o de otro árbol (digest de la copia) | SHA viejo no cuenta | No: hay que volver a verificar |

## 6. Criterios de aceptación (verificables, todos con fixture sintético)

- **AC-1 (VI-M03a).** Un contrato con una postcondición `python3 -m unittest` y un test nuevo con `@skip`: `yema verificar` da PASS, pero el manifiesto no incluye ese test. Por eso el resumen avisa «test añadido por la ejecutora, no es oráculo». Además, un test preexistente que falla da FAIL y `transicion cerrado` sin `--excepcion` sale ≠ 0.
- **AC-2 (VI-M04a).** Una orden listada reescribe un test preexistente bajo Landlock. `yema verificar` da FAIL «oráculo alterado» con la ruta, sin ejecutar la orden.
- **AC-3 (VI-M02a).** Un script fijado importa `helper.py` y se altera `helper.py`. La puerta deniega la orden con el motivo «cierre transitivo cambió». Con `helper.py` intacto, la orden corre (control positivo).
- **AC-4 (M09).** Una postcondición que duerme más que el tiempo límite da UNKNOWN. Sin bwrap de confianza da ERROR. Ninguna de las dos deja cerrar sin excepción.
- **AC-5 (M08/M14).** Un recibo de verificación de otra huella, o de un árbol cambiado después, da STALE y no permite cerrar.
- **AC-6 (VI-M08a).** Truncar las dos últimas líneas de la evidencia después de una transición anclada: `yema evidencia <id>` dice «cadena ROTA».
- **AC-7 (VI-M15a).** Un contrato sin `red` cuya orden lee `$GH_TOKEN` ficticio y hace `connect()` a 127.0.0.1: la variable no existe y la conexión falla con ABI ≥ 4. Con ABI < 4, el resumen dice «SIN RED AISLADA».
- **AC-8 (M16, positivos).** Un contrato correcto, con tests intactos y postcondiciones que pasan, cierra sin excepción. Un contrato con `red` y `git-remoto` hace push con su entorno declarado.
- **AC-9.** La suite completa sigue en verde (`python3 -m unittest discover -s pruebas`). Los contratos sin `oraculo` verifican y firman igual que hoy (`test_scripts_fijados.py:45,49` y `test_evidencia.py:17,23` sin cambios).

## 7. Falsador, comparador y abandono

- **Comparador.** Se compara B, Yema `0ab314c` con cierre manual, frente a D, B más Y-VI-1. Mismas tareas, mismos contratos sintéticos y mismo modelo, en un sandbox con datos ficticios. Si un control ya existe en B, no se retira en producción: la ablación se hace solo en el sandbox (tesis §14.1). Se mide:
  - las falsas aceptaciones sobre el corpus VI-M02a, M03a, M04a, M08a y M15a, más M09;
  - los falsos rechazos sobre M16;
  - la latencia de `yema verificar`;
  - el número de excepciones pedidas a la persona.

  Unidad: mutante × comparador, con 3 repeticiones. Presupuesto del ensayo: 6 h, igual que PCE-H1 en el corpus de mutantes. Los umbrales se fijan antes de ejecutar.
- **Falsador.** Y-VI-1 queda refutada si B ya rechaza todo el corpus, o si D rechaza algún M16. También si la latencia p95 de verificar pasa de 2× la de `yema prueba` sobre la misma orden sin detectar ningún mutante adicional.
- **Abandono.** Si la refutan, se queda solo un aviso en `yema resumen` («al cerrar nadie ejecuta estas postcondiciones») y los tests de regresión de los mutantes. Se documenta el resultado nulo.

## 8. Alcance, no objetivos y efectos autorizados

- **Alcance.** `nucleo/contrato.py`, `puerta.py`, `aislar.py`, `evidencia.py`, `firma.py` y `yema.py`, con sus pruebas. Hace falta **un contrato aparte aprobado por la persona**, porque Yema no toca su núcleo (`AGENTS.md`).
- **No objetivos:**
  - demostrar corrección: un PASS es empírico (rc 0 en la caja), no una prueba;
  - comprobar el campo `espera` en prosa;
  - matar procesos al revocar (es de SE-498);
  - el ancla externa (SE-499);
  - los fallos abiertos del arnés ante un timeout del hook (CGHE Y21).
- **Efectos.** Implementarlo requiere `escribir` y `ejecutar` en el repo de Yema. Verificar no requiere efectos nuevos: `yema verificar` lee y ejecuta en la caja.

## 9. Departures declaradas

- **PASS no significa lo pedido.** Un test que pasa demuestra la propiedad que el test expresa. Si el test es pobre, PASS no dice nada (H3 del dictamen).
- **El manifiesto lo calcula la CLI en la aprobación sobre el árbol de ese momento.** Si la ejecutora ya había tocado tests antes de pedir la aprobación, quedan congelados así. Mitigación: el resumen enseña la ruta y el hash corto de cada fichero del oráculo y cuántos difieren de `HEAD` de git.
- **Las importaciones locales se resuelven estáticamente.** Son `import` y `from` de Python dentro de la raíz. Los imports dinámicos, `source` de bash y los datos leídos en tiempo de ejecución se cubren solo si se declaran en `ambito.oraculo`.
- **La red con Landlock solo cubre TCP (bind y connect)** [S: por documentación del kernel, sin ensayar aquí]. UDP y los sockets unix no quedan cubiertos. ABI ≥ 6 ya acota sockets abstractos y señales (`aislar.py:109`).

## 10. Riesgos y decisiones abiertas

| Riesgo | Coste | Arreglo o decisión |
|---|---|---|
| Más fricción al cerrar: las postcondiciones `git status` o con red dan NOT_RUN (por ejemplo, la de push de los contratos de documentación) | Una confirmación más de la persona por contrato | Que la persona decida si NOT_RUN con confirmación basta o si se permite que una orden marcada corra fuera de la caja |
| El entorno mínimo rompe órdenes que hoy funcionan (credenciales de push, `SSH_AUTH_SOCK`) | Contratos que fallan tras actualizar | `ambito.entorno` explícito y que el resumen lo enseñe; AC-8 lo cubre |
| Kernel con ABI < 4 y contrato sin red | Sigue habiendo red | Decisión de la persona: declararlo (propuesto) o negarse a correr con `obligatorio` |
| El `yema` instalado no es `origin/main` (CGHE A1, dictamen D-11) | Nada de esto tiene efecto hasta actualizar el checkout | Acción de la persona, previa a medir |
| Deferencia: el PASS sustituye la mirada de la persona | Falsa certeza | El resumen de cierre dice qué cubre el oráculo y qué no (NOT_RUN, departures) |
| La caja no se anida. Comprobado el 2026-12-01 al escribir esta spec: `python3 -m unittest discover -s pruebas`, lanzada como orden concedida (bajo Landlock), da 7 fallos en `test_aislado` (`bwrap: setting up uid map: Permission denied`) y errores en `test_codex*` (`Permission denied: '/'`, `git init`). Los ficheros cambiados son solo `.md` y ningún test los lee | Si `yema verificar` corre desde una orden de la ejecutora, todo da ERROR | `yema verificar` la lanza la CLI fuera de la orden (cierre por la persona o el ciclo de la puerta), nunca como orden concedida. Dentro de una orden, ERROR explícito con este motivo |
| Coste del hash transitivo en cada orden | Latencia de la puerta (timeout del hook, 10 s) | Medir en AC-3. Si pasa de 1 s, se hace solo al cierre |

Política ante lo desconocido: UNKNOWN, ERROR y NOT_RUN nunca equivalen a PASS (tesis §5.5). La excepción es de la persona, con motivo, y no convierte el resultado en PASS.
Privacidad y portabilidad: el recibo guarda rutas relativas y hashes, no contenido. Vive en el estado privado y no es portable fuera de la máquina (VI-OP08 queda fuera).
Reversión: cada adaptación es opcional por contrato (`oraculo`, `entorno`). Sin ellas, el comportamiento es el de `0ab314c`, salvo la ejecución en el cierre, que se puede retirar con una enmienda de política.
Aprobación: **pendiente**.
