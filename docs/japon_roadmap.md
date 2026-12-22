# Japón 2026: roadmap de la serie de vlogs (Parte 1 = días 1-4)

Fecha: 2026-12-15. Material: `E:\Proyectos\Japón 2026\` (solo lectura, como todo el material original).

## 0. Decisiones (2026-12-15)

| Tema | Decisión |
|---|---|
| Formato | YouTube, **horizontal 16:9** (timeline 3840x2160 a 29.97, igual que el material). Los 5 clips verticales van con el fondo `blur` (reframe en horizontal, que habrá que añadir) |
| Duración | **30 min como máximo** para la Parte 1 (unos 7 por día); puede quedar más corta |
| Mapas | combinación: Google Maps Static API cuando haya key, y si no capturas tuyas u OpenStreetMap. Funciona sin key |
| Subtítulos | nuevo **estilo guardado `boxed-phrase`** para videos de ritmo lento: la misma caja `boxed`, pero frases de hasta 5 palabras cortadas en las pausas. `boxed` (1 palabra) sigue siendo el de los videos rápidos |
| Japonés | subtítulos traducidos al español **solo si ese audio aporta**; si no, ese audio se silencia o se corta |
| Blur de caras | **render directo** (capa ProRes 4444 con alfa sobre la toma). Si en algún tramo no queda bien, se marca para hacerlo a mano en Resolve |
| Flujo | un skill **`real-life-vlog`** (§6) con el mismo formato de entrega que `daily-workout` |

## 1. Qué hay en el material

| Día | Carpeta | Clips | Minutos | Notas |
|---|---|---|---|---|
| 1 | `Dia 1` | 20 | 13.7 | 3 verticales (1728x3072), 2 clips de menos de 1 s |
| 2 | `Dia 2` | 12 (+6 JPG) | 15.2 | 1 vertical de 2:55, 1 clip 1080p sin audio (0026), vuelo |
| 3 | `Dia 3 - Llegamos a shinagawa` | 13 | 11.1 | llegada, Shinagawa |
| 4 | `Dia 4 - Osaka` | 37 (+6 JPG) | 33.9 | 4 clips de unos 4:30 |
| **Total** | | **82 MP4 + 12 JPG** | **unos 74** | unos 63 GB |

- Cámara: **DJI Osmo Pocket 4** (OP-041). HEVC 4K 29.97 fps en horizontal, salvo 5 clips verticales.
  Todos tienen su `.LRF` (baja resolución), así que el análisis (movimiento, caras, contenido) puede ir rápido sobre ellos.
- Audio: **una sola pista estéreo por clip** (micrófono de la cámara). No hay una pista por persona,
  así que separar "yo" de "los demás" requiere identificar al hablante (diarización).
- **No hay GPS**: el EXIF de las fotos tiene GPS vacío (estado `V`) y los MP4 no traen ubicación.
  La ubicación debe venir de otra fuente (ver §4, paso 9).
- Reloj: los nombres de archivo usan la hora de casa (UTC-5) y `creation_time` está en UTC, que es fiable.
  Hora de Japón = UTC+9 (14 h más que el nombre del archivo). Las carpetas cuadran con los días de Japón.
- En Free Resolve, HEVC 4K va lento: hay que usar los proxies DNxHR de `vedit copies`
  (caben de sobra: 780 GB libres en E:).
- `Parte 1\Untitled Project` es una carpeta de proyecto vacía.

## 2. Requisitos frente a lo que ya existe

| # | Requisito | Ya existe en vedit | Falta |
|---|---|---|---|
| R1 | Sin caras de acompañantes (b-roll, recortar o difuminar) | detección de caras OpenCV (`reframe face`) | **reconocer mi cara frente a las demás**, marcar caras por tramo en el digest, reglas del plan y una capa de blur (render) |
| R2 | Solo movimientos de cámara suaves | `vedit.motion` (actividad en keyframes, lectura de LRF) | **análisis de movimiento de cámara** (flujo óptico, sacudidas y tirones), con los tramos usables en el digest |
| R3 | Tomas de comida, paisaje o cosas interesantes con duración para comentar | segmentos `work` (sin voz, enteros) y la duración en el plan | **qué se ve en cada toma** (comida, paisaje, calle...), tipo de segmento `shot` y un mínimo de segundos para comentar |
| R4 | Pre-edit primero, voiceover después | build, preview, report | **flujo de dos pasadas**: timeline "lista para VO" y después integrar la VO (alinear, reajustar, ducking) |
| R5 | No usar ciertos audios | silencio y transcripción | campo `audio` por segmento (`keep`/`low`/`mute`) y avisos de audio de otras personas |
| R6 | Música adecuada a las tomas | `music.playlist`, `music_changes`, crossfades, beats | etiquetas de ánimo en la biblioteca y música por día o resumen |
| R7 | Resumen de glimpses al final de cada día; el siguiente día empieza de golpe mientras la música se desvanece | `glimpse` (solo series de ejercicio), sincronía con beats | `show: glimpse` para cualquier segmento, sección `recap` y **fade de la música por encima del corte de día** |
| R8 | Título del día con un subtítulo de lugar | títulos (Basic Title) | título de dos líneas (título + lugar) |
| R9 | Calificar comidas de 0 a 10 con un rótulo | títulos | **detectar "le doy un 8" en la VO**, rótulo de calificación, lista de comidas por día y b-roll de comida no grabada (fotos de internet) |
| R10 | Subtítulos de hasta 5 palabras, ajustados a la voz | captions (`max_words`, cortes por pausa o coma) | aspecto `boxed` con frases de hasta 5 palabras (hoy `boxed` muestra 1 palabra) y cortes por pausa |
| R11 | Subtítulos de otras personas con fondo de color semitransparente | caja negra al 50% | **¿quién habla?** (diarización), color por hablante en la capa de captions y quizá traducir el japonés |
| R12 | Imagen de Google Maps al mencionar un lugar | — | detectar lugares en la VO, obtener la imagen del mapa y colocarla como foto |
| R13 | Fotos sin ocupar toda la pantalla (el b-roll sí la ocupa) | b-roll `fill`/`fit`, `adjust-transform` (escala y posición) | **colocación "foto en recuadro"** sobre el vídeo (escala, posición, borde preparado en el PNG) |
| N1 | (Opcional) mapa animado con pin = mi cara sin fondo | FCPXML con keyframes de posición y escala | fuente de ubicación, imagen del mapa por zona, PNG de la cara recortada y animación con keyframes (sin render) |

## 3. Herramientas y material

**Ya instalado**: FFmpeg, faster-whisper en la RTX 5060, librosa, OpenCV 4.14 (incluye los detectores
YuNet y SFace), onnxruntime, Pillow, numpy, requests. Biblioteca de música en `E:\Proyectos\Musica`
(107 pistas usables: J-pop, City pop, Lo-Fi, Synthwave, Kinda chill...).

**Falta (descarga o instalación)**:
- Modelos ONNX de OpenCV: `face_detection_yunet` y `face_recognition_sface` (unos 40 MB, opencv_zoo).
  Se ejecutan con lo que ya hay.
- Modelo ONNX de identificación de voz (por ejemplo WeSpeaker o 3D-Speaker, unos 25 MB) con onnxruntime.
  Es la alternativa ligera a pyannote, que pediría torch con CUDA 12.8 para la serie 50 y un token de HuggingFace.
- Mapas: **Google Maps Static API + Geocoding** (requiere API key con facturación; las imágenes deben llevar
  la atribución de Google y no editarse), o **capturas tuyas** de Google Maps (lo más simple), o
  mapas de OpenStreetMap (gratis, con la atribución "© OpenStreetMap").
- (Opcional) `rembg` para recortar tu cara, o un PNG que tú hagas una sola vez.

**Material que tienes que aportar tú**:
- 2-3 fotos de tu cara (referencia para distinguirte de los demás) y 30 s de tu voz (sirve la propia VO).
- Por día: notas rápidas de qué comiste (con o sin grabación), lugares visitados y qué no debe oírse.
- Fotos de las comidas no grabadas (de internet; para YouTube conviene que sean libres o con permiso).
- Si tenías activa la **Cronología (Timeline) de Google Maps** en el móvil, su exportación (JSON)
  da tu ubicación minuto a minuto. Es la base ideal para el mapa N1 y para los subtítulos de lugar.
- Música: pistas para el día, más bien chill o J-pop/City pop, y **un tema fijo de "resumen del día"**
  que se repita en toda la serie y le dé identidad.
- La grabación de la VO (micrófono y lugar tranquilo).

## 4. Escalones

Cada paso termina con algo revisable. El código nuevo lleva sus tests (`tests/media/`) y la doc en `resolve_notes`.

**0. Decisiones**: tomadas (ver §0).

**1. Ingesta** (casi todo ya existe): un comando nuevo, `vedit vlog-job`, crea `jobs/japon_p1.yaml` desde las
carpetas de los días (una sección por día; título y lugar sugeridos a partir del nombre de la carpeta, que tú corriges).
`vedit probe`, proxies (`vedit copies`, render pesado: primero dry-run y confirmación) y `vedit transcribe`
de todos los clips (habla en cámara). La hora de Japón se calcula desde `creation_time`.

**2. Análisis de movimiento de cámara** (nuevo, `vedit.camera`): flujo óptico sobre los LRF, con
velocidad, aceleración y tirones por cada 0.5 s. Cada tramo se etiqueta como `estable` / `paneo suave` /
`caminando` / `brusco`, y en el digest solo se ofrecen tramos suaves de una duración mínima.
**Calibración**: tú marcas a mano los tirones del Día 1 y se puntúa como en `score_sets.py`.

**3. Caras** (nuevo, `vedit.faces`): YuNet + SFace sobre los LRF. Cada tramo queda como `sin caras` / `solo yo` /
`otra persona (pequeña / grande, segundos)`. El digest lo muestra y el plan debe resolverlo: no usarlo, taparlo con
b-roll o pedir `blur`.

**4. Contenido de cada toma**: hojas de keyframes por clip (miniaturas de los LRF). Claude las etiqueta una sola
vez (comida, paisaje, templo, calle, transporte, hotel...) y las etiquetas se guardan en caché y entran
en el digest como texto. Así el plan trabaja con resúmenes y no con la imagen (regla 5).

**5. Quién habla y qué no se oye** (nuevo): identificación de voz por frase (yo / otra persona / japonés),
con correcciones manuales en el job (`speakers`, igual que `transcript_fixes`) y una lista de audios que deben
silenciarse. El digest marca `[voz: otra]`.

**6. Esquema de plan "travel"** (extensión de `plan.py` y `docs/plan_schema.md`):
- `days[]`: título + lugar (título de dos líneas) y las secciones de cada día.
- segmentos `shot` con `hold` (segundos para comentar; comida y paisajes de 5 a 8 s) y `audio: keep|low|mute`.
- `recap` al final de cada día: glimpses de 1-1.5 s cortados al beat con su música; en el corte de día la música
  **se desvanece por encima** del arranque del día siguiente.
- `blur[]` (zona y tramo), `photos[]` (foto en recuadro: tamaño y posición) y marcadores `vo` (dónde comentar
  y qué: "califica el ramen", "nombra el templo").
- Plantilla `jobs/_travel.yaml` + `docs/travel_template.md` + una skill `travel-vlog`, para reutilizarlos en las partes 2..N.

**7. Pre-edit v1, listo para la VO** (build + storyboard + preview): sonido ambiente bajo, música provisional,
títulos de día y resúmenes ya montados, más un **guion sugerido** por toma (qué comida calificar, qué lugar
nombrar o qué contar), para ayudarte con la duda de qué decir. Tú lo revisas y lo apruebas.

**8. Grabas la VO (tú)** sobre la preview o en Resolve (Fairlight) y exportas un WAV que empieza en el 0 del
timeline v1. También reúnes las fotos de la comida no grabada.

**9. Integración de la VO** (nuevo): transcribir la VO, partirla en frases y anclar cada frase a la toma que
tenía debajo (ID de toma + desfase). Así, si una toma se alarga o se acorta, la VO la sigue. El ducking de la música
y del ambiente bajo la VO ya existe en música.

**10. Gráficos que salen de la VO**:
- Calificaciones: "le doy un 8" y similares → rótulo `8/10` (formato fijo) durante unos 2 s.
- Lugares mencionados → mapa con pin en un recuadro (foto, no pantalla completa).
- Comida no grabada → foto en recuadro cuando la nombras.
- Subtítulos: frases de hasta 5 palabras cortadas en las pausas; mi voz sobre caja negra y las demás voces sobre
  caja de color semitransparente (capa de captions: render, con confirmación). Nunca bajo un título.

**11. Blur de caras restantes** (render de una capa ProRes 4444 con alfa, solo en los tramos necesarios; con
confirmación). Alternativa sin render: marcadores para hacerlo tú con el tracker de la página Color de Free Resolve.

**12. Revisión y entrega**: comprobar la importación en Resolve y añadir el perfil `youtube` a `vedit deliver`
(el actual, `tiktok`, es 1080x1920). Propuesta: 3840x2160 a 29.97, H.264 High a unos 45 Mbps (la recomendación de
YouTube para 4K30 SDR), AAC 320k y -14 LUFS, con opción de 1080p. El `descripcion.txt` lleva título, descripción,
**capítulos por día** (marcas de tiempo sacadas del timeline) y los créditos de la música.

**13. (Opcional) Mapa de la serie**: tu ubicación sale de la Cronología de Google, o de una lista de lugares por
segmento. Un mapa grande por zona (Japón / Tokio / Osaka) como imagen, más el PNG de tu cara recortada como pin.
El "viaje" se anima con keyframes de posición y escala del FCPXML: sin render y editable en Resolve. Va de
minimapa en una esquina durante los tramos de desplazamiento, o a pantalla completa en las transiciones entre ciudades.

## 5. Choques con preferencias guardadas

- Subtítulos: resuelto con `boxed-phrase` para videos de ritmo lento; `boxed` (1 palabra) se queda para los rápidos.
- Hasta ahora nunca hemos hecho renders de fondos (reframe). Aquí el blur de caras y la capa de captions de colores
  sí son renders: se generan solo donde hace falta y siempre con confirmación.

## 6. Skill `real-life-vlog`

`/real-life-vlog <carpeta de la parte> [planear | preedit | voz | generar | renderizar]`, por ejemplo
`/real-life-vlog "E:/Proyectos/Japón 2026/Parte 1"`. Las carpetas de los días se toman de la carpeta padre
(`Dia N...`) y en la primera ejecución se pregunta qué días forman la parte. El estado se guarda en
`edit_plans/<name>/<name>_status.json` (igual que `daily-workout`), con `name` = `japon_p1`.

| Fase | Qué hace | Termina cuando |
|---|---|---|
| 1. Planeación | job, ingesta, análisis (cámara, caras, contenido, voces), digest, plan por días, storyboard y todas las dudas en un solo mensaje | apruebas el plan |
| 2. Pre-edit | timeline listo para la VO + preview + **guion sugerido** (qué calificar, qué lugares nombrar), con revisiones | apruebas el pre-edit y grabas la VO |
| 3. Voz | integrar el WAV de la VO: frases ancladas a las tomas, calificaciones, mapas, fotos y subtítulos por hablante | — |
| 4. Generación | build + preview, revisiones hasta que te guste (igual que `daily-workout`) | apruebas una versión |
| 5. Renderizado | blur de caras y capa de captions (renders, con confirmación), y luego `vedit deliver --profile youtube` | entrega hecha |

Entrega, igual que `daily-workout` (solo archivos nuevos, nunca se sobrescribe; la segunda entrega lleva `_v2`):
- `<carpeta de la parte>/Archivos de edición/`: `<name>.fcpxml`, `<name>.srt`, `<name>_subtitulos.mov`,
  `<name>_blur.mov` (si hay), las imágenes de mapas y fotos usadas, `<name>_reporte.md` y `creditos.txt`
- `<carpeta de la parte>/Export/`: `<name>.mp4` (perfil youtube) y `descripcion.txt` (título, descripción,
  capítulos y créditos)

El skill se escribe **a la vez que se construyen las piezas** (pasos 1-12). Cada fase se activa cuando sus comandos
existen y están probados, así el skill nunca nombra comandos que todavía no existen.

## 7. Orden de trabajo propuesto

1. Pasos 1-3 (job, ingesta, proxies, movimiento de cámara, caras) + calibración con tus marcas del Día 1.
2. Paso 4-6 (contenido, voces, esquema del plan) → fase 1 del skill y plan de la Parte 1 para tu revisión.
3. Paso 7 → fase 2: pre-edit y guion para que grabes.
4. Pasos 9-11 → fases 3-4 con tu VO real.
5. Paso 12 → fase 5 y la primera entrega. El paso 13 (mapa animado) va después, ya con la serie en marcha.
