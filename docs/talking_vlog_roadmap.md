# Skill `talking-vlog`: roadmap

Fecha: 2026-12-20. Videos de una persona hablando a cámara (uno o varios clips) → video terminado para
TikTok, Instagram o YouTube, con la misma entrega que `daily-workout`. Es distinto de `real-life-vlog`
(viajes de varios días, [japon_roadmap.md](japon_roadmap.md)), aunque comparten piezas (subtítulos por frases,
perfiles de `deliver`).

## 0. Decisiones (2026-12-20)

| Tema | Decisión |
|---|---|
| Nombre | `talking-vlog`: `/talking-vlog <archivo o carpeta> [planear \| generar \| renderizar]` |
| Fuente | uno o varios clips (archivos, carpeta o patrón). Varios clips van en orden de `creation_time` |
| Formato | se pregunta en cada video: portrait o landscape |
| Destino | TikTok, Instagram o YouTube. **La mejor calidad que permita el material de origen** (§2.5) |
| Gancho | se puede poner al inicio un pedazo de más adelante; se propone y revisa en la planeación |
| Subtítulos | `boxed`, **3 palabras por caja** por defecto (configurable), cortadas en las pausas |
| Música | chill (`Lo-Fi`, `Kinda chill`...), baja, con ducking bajo la voz; créditos en la descripción |
| B-roll | el skill detecta oportunidades **aunque todavía no haya material**; cuando apruebas una, se consigue material (tuyo o de stock) |
| Títulos / cierre | se pregunta; **por defecto no hay** |
| Miniatura | parte del skill: candidatas en la planeación y la elegida se entrega en `Export/` |

## Estado (2026-12-20)

Hecho y con tests: §2.1 `vlog-job`, §2.2 `boxed` con N palabras (cortes en pausas; también sirve para el
`boxed-phrase` de Japón), §2.3 `hook` + `max_static`, §2.4 `broll_wanted` + tarjetas + `scripts/stock_search.py`
(Pixabay; Pexels en pausa), §2.5 perfiles de `deliver` + `--video-only`, §2.6 `--post`, §2.7 `vedit thumbnail`,
el skill `.claude/skills/talking-vlog/` y [talking_vlog_template.md](talking_vlog_template.md).
Probado de punta a punta con `tests/media/speech_es.mp4` (job, digest, plan con gancho y tarjeta, preview,
miniatura, entrega en dry-run). Falta: la primera prueba con un video real (caras en la miniatura, ritmo de
los zooms, importación en Resolve) y `--upscale 1440p` para YouTube (no hecho).

## 1. Qué ya existe

| Pieza | Dónde |
|---|---|
| Corte de silencios, transcripción, digest con IDs | `vedit digest` |
| Plan, revisiones, rebase, storyboard | `vedit plan`, `--revise`, `--rebase`, `vedit storyboard` |
| Zooms por énfasis (`punchy`, `auto`) | `vedit.zooms` |
| Música en A2 con ducking, playlist, fade | `vedit.music` |
| Subtítulos `boxed`, `max_words` | `vedit.captions`, job `captions.max_words` |
| Portrait / landscape, reframe `blur` | job `format`, `resolution`, `reframe` |
| Preview, entrega en `Archivos de edición/` + `Export/` | `vedit preview`, `vedit deliver` |
| Biblioteca de música sin problemas de copyright | `scripts/music_library.py` |
| Detección de caras (para la miniatura) | OpenCV (`.[reframe]`) |

## 2. Qué falta

### 2.1 Job: `vedit vlog-job`
`python -m vedit vlog-job <archivos|carpeta> --format portrait|landscape --music <pista> [--max-words 3]
[--target <s>] [--dry-run]` → `jobs/<name>.yaml` desde la plantilla nueva `jobs/_talking_vlog.yaml`
(silencio ajustado, zooms `punchy`, `boxed` a 3 palabras, música chill a volumen bajo, sin títulos).
`<name>` sale del archivo o de la carpeta. La resolución del timeline sale del material (§2.5).

### 2.2 Subtítulos `boxed` con N palabras
Hoy `boxed` va fijo a 1 palabra y 1 línea. Con N > 1:
- frases de hasta N palabras, cortadas en pausas y comas (nunca a media frase si una pausa queda cerca);
- 1 línea si cabe en el ancho, si no 2;
- el recorte de palabras largas (`max_word`) solo con N = 1;
- tamaño correcto en landscape.
Es el mismo `boxed-phrase` del roadmap de Japón (R10): se hace una vez y sirve para los dos skills.

### 2.3 Retención (plan + avisos de `vedit plan`)
- **Gancho** (`hook` en el plan): un fragmento de 2-4 s de un segmento posterior (por palabras, no por
  frames), al inicio. Por defecto el fragmento también se queda en su lugar; el plan puede quitarlo de ahí.
  Va en la revisión de la fase 1 como una decisión explícita.
- Sin relleno: fuera tomas repetidas ("no, otra vez"), muletillas, frases duplicadas (el plan elige la mejor toma).
- **Algo nuevo en pantalla cada ~6 s**: regla `max_static` en `vedit.zooms` (añade un zoom suave o un cambio de
  encuadre si no hay corte, zoom ni b-roll), y un aviso en el plan si un tramo largo no tiene nada.
- Duración frente al objetivo; aviso si sobra.

### 2.4 B-roll: oportunidades → material
1. **Oportunidades** (fase 1): el plan lleva `broll_wanted[]`: `{over, offset, seconds, show, why, query}`
   (qué mostrar, por qué ayuda y una búsqueda de stock en inglés). También se proponen cortes a otros momentos
   de los mismos clips (no piden material nuevo).
2. **Revisión**: apruebas, cambias o descartas cada una.
3. **Placeholder**: una oportunidad aprobada sin material aparece en el preview como una tarjeta
   "B-ROLL: <qué mostrar>" con su duración exacta, así el ritmo se revisa antes de conseguir nada.
   En el FCPXML no entra nada (o un hueco marcado en el reporte).
4. **Material**: lo grabas tú, o se busca stock. `scripts/stock_search.py "<query>"` (Pexels y/o Pixabay,
   API key gratis que pones tú en `.env`; nunca se descarga sin tu OK) guarda en `cache/stock/` con su
   licencia y autor en un `credits.txt`. Tus clips se dejan en `<carpeta>/broll/` (solo lectura, como todo original).
5. El job añade los archivos a `assets.broll`, digest, `plan --rebase`, y la oportunidad pasa a `broll` normal.
   Los créditos de stock que pidan atribución van a `descripcion.txt` como los de la música.

### 2.5 Calidad: "la mejor posible según el origen"
- **Timeline**: la resolución y el frame rate nativos del material en la orientación pedida (4K landscape →
  3840x2160; 4K landscape para portrait → 2160x3840 con `blur`; 1080p → 1080p). Nunca se escala por encima del
  material, salvo el caso de abajo.
- **Perfiles de `deliver`** (`--profile tiktok|instagram|youtube`):
  - `tiktok` / `instagram`: 1080x1920 (o 1920x1080), H.264 High, el perfil actual (16 Mbps, 2 pasadas). Las apps
    vuelven a comprimir todo y no ganan nada por encima de 1080p.
  - `youtube`: la resolución del timeline. 4K30 a ~45 Mbps, 4K60 a ~68 Mbps, 1080p a ~12-16 Mbps (recomendaciones
    de YouTube para SDR), AAC 320k, -14 LUFS. Opción `--upscale 1440p` para material 1080p (YouTube le da mejor
    códec a 1440p+); se pregunta, no es el default. Hay que comprobar estas cifras antes de implementarlo.
  - frame rate del material, siempre.
- Un mismo video se puede entregar con varios perfiles (una entrega por perfil, nombres `<name>_youtube.mp4`...).

### 2.6 Descripción para el post
`vedit deliver --post <archivo>`: el texto lo propone el skill en la fase 1 (descripción corta, 3-5 hashtags,
según la plataforma) y se aprueba con el plan; `deliver` le añade los créditos de música y stock que hagan falta
y lo escribe en `Export/descripcion.txt`. Sin `--post` se queda el formato actual de los días de ejercicio.

### 2.7 Miniatura (nuevo, `vedit.thumbnail`)
1. **Candidatas** (Python, fase 1): frames de los segmentos que quedan en el plan, puntuados por nitidez,
   cara detectada y tamaño de la cara, ojos abiertos / expresión (OpenCV YuNet), y que no sea un frame borroso
   de movimiento. Se sacan ~6 en una hoja de contacto (`<name>_miniaturas.png`) para que las veas tú y yo.
2. **Texto**: el plan propone 2-3 textos cortos (3-5 palabras, el gancho del video).
3. **Composición** (Pillow, determinista): el frame a resolución completa desde el original, recorte a la
   proporción, texto grande en Montserrat con caja o contorno, legible en miniatura pequeña. Tamaños:
   YouTube 1280x720 (16:9, < 2 MB), portada TikTok/Instagram 1080x1920 con el texto en la zona segura central.
   Plantilla fija (fuente, colores, posición) para que todos los videos se vean de la misma serie.
4. **Entrega**: `deliver` copia la elegida a `Export/<name>_miniatura.png` (no se sobrescribe, `_v2`).
   No se recortan fondos ni se usan caras de otras personas.

## 3. El skill: `/talking-vlog <archivo o carpeta> [planear | generar | renderizar]`

Estado en `edit_plans/<name>/<name>_status.json` (como `daily-workout`): `job`, `plan`, `plan_approved`,
`format`, `profiles`, `max_words`, `titles`, `hook`, `broll_wanted` (aprobadas / con material), `thumbnail`
(frame + texto elegidos), `post`, `preview`, `version_approved`, `delivered`.

**Fase 1: Planeación**
1. Preguntas iniciales en un solo mensaje: formato, plataforma(s), palabras por caja (3), música (2-3 pistas chill
   de la biblioteca), ¿títulos o cierre? (por defecto no), duración objetivo.
2. `vlog-job`, `probe`, `digest` (transcripción en segundo plano).
3. Plan: gancho, cortes, orden, b-roll de los mismos clips, `broll_wanted`, texto del post y de la miniatura.
4. Storyboard + hoja de miniaturas candidatas.
5. "Qué va a ser": secciones con tiempos, gancho, qué se corta y por qué, oportunidades de b-roll, miniaturas.
6. Todas las dudas en un mensaje: palabras mal transcritas (`transcript_fixes`), momentos dudosos, gancho,
   cada oportunidad de b-roll (sí / no / la grabo yo / stock), miniatura y texto, post.
7. B-roll aprobado: búsqueda de stock (con tu OK para descargar) o espera a tus clips; job, digest, rebase.
8. Cambios → revisión → nueva versión del plan. Al aprobar: `plan_approved`.

**Fase 2: Generación** (se repite)
`build --captions off --preview --yes` (placeholders donde falta b-roll), reviso yo los frames de riesgo
(gancho, cambios de b-roll, subtítulos, final), te lo paso, revisión, siguiente versión.
Material nuevo de b-roll se integra aquí también. Al aprobar: `version_approved`.

**Fase 3: Render** (con confirmación, son renders de minutos)
`build --captions boxed --max-words N --yes` (capa de subtítulos), miniatura final a resolución completa,
`deliver --to <carpeta> --profile <p> --post <post> --thumbnail <png> --yes` por cada plataforma.
Se comprueba el archivo final (tamaño, fps, bitrate, loudness y 4-6 frames) y se entrega:
- `Archivos de edición/`: `<name>.fcpxml`, `.srt`, `<name>_subtitulos.mov`, `<name>_reporte.md`, `creditos.txt`
- `Export/`: `<name>[_perfil].mp4`, `<name>_miniatura.png`, `descripcion.txt`

Si la fuente son varios archivos sueltos en carpetas distintas, se pregunta en qué carpeta entregar.

## 4. Orden de trabajo

1. §2.2 subtítulos `boxed` con N palabras (también desbloquea Japón).
2. §2.1 `vlog-job` + plantilla, varios clips.
3. §2.3 gancho + `max_static` (esquema del plan, `docs/plan_schema.md`, tests).
4. §2.4 oportunidades de b-roll + placeholders en el preview; después `stock_search.py`.
5. §2.5 + §2.6 perfiles de `deliver` y `--post`.
6. §2.7 miniatura.
7. El skill `.claude/skills/talking-vlog/SKILL.md`, `docs/talking_vlog_template.md`, CLAUDE.md, y una
   prueba completa con un video real tuyo. Cada fase del skill se escribe cuando sus comandos existen y están probados.

## 5. Pendiente de decidir

- Fuente de stock: Pexels, Pixabay o las dos (las dos son gratis y permiten uso comercial; necesitan API key).
- Estilo fijo de la miniatura (colores, fuente, contorno o caja): se propone con el primer video y queda como plantilla.
- Si quieres que el gancho lleve algo que lo marque (un zoom, un sonido "whoosh" o un corte a negro de 1 frame).
