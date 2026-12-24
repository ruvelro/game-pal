# game-pal · Fase 2: cualquier juego

24 de diciembre de 2026 · Estado: **plan aprobado** con las recomendaciones de la sección 4. Cada hito se construye en su propia rama; lo que aquí se describe no existe hasta que su hito entra en `main`.

## 1. Objetivo

Hoy game-pal aconseja bien en un juego para el que alguien ha escrito un perfil, y solo se ha probado y afinado de verdad con Stardew Valley. La fase 2 busca que sirva desde el primer minuto con **cualquier** juego: se abre el juego, game-pal sabe cuál es, mira la pantalla, responde y sabe dónde buscar lo que no sabe. Un perfil deja de ser un requisito y pasa a ser una mejora.

No cambian los principios de `docs/spec.md`: local primero, privado por defecto, el jugador manda, nada de leer la memoria del juego ni de pulsar teclas, nada depende de coordenadas, y nada se descarga ni sale del equipo sin que el jugador lo sepa.

## 2. Estado actual

### 2.1 Lo que ya es genérico

La arquitectura de la fase 1 ya separa el juego del código en casi todo. Esto vale tal cual para cualquier juego:

| Parte | Dónde | Notas |
| --- | --- | --- |
| Captura de la ventana en los tres sistemas | `gamepal/capture/` | Elige ventana por proceso o por título (`match_window`, `capture/base.py:73`) |
| OCR, hash perceptual y bucle de observación | `gamepal/perception/` | Sin nada de ningún juego |
| Señales declarativas, clasificador y extracción | `gamepal/profiles/signals.py`, `gamepal/perception/classifier.py`, `extract.py` | Todo sale del YAML del perfil |
| Vocabulario | `gamepal/perception/vocabulary.py` | YAML del perfil y textos del juego; solo admite SJSON (`profiles/model.py:107`) |
| Registro de evidencia por rangos | `gamepal/evidence/ledger.py`, `service.py` | El mecanismo es genérico; los tipos de dato, no (ver 2.2) |
| Lector de guardado como plugin con confianza por hash | `gamepal/plugins.py` | Interfaz `SaveReader` de dos métodos |
| Conocimiento por URL y ficheros, índice híbrido y citas | `gamepal/knowledge/fetch.py`, `extract.py`, `store.py`, `service.py` | Cualquier web pública |
| Modelos, enrutado, voz, overlay, memoria, actividad | `gamepal/providers/`, `voice/`, `overlay/`, `memory.py`, `activity.py` | Sin nada de ningún juego |
| Respuesta mirando la captura | `gamepal/assistant.py:453` y `:551` | Solo si hay modelo con visión y la pregunta habla de lo que se ve |
| Perfil genérico y esqueleto de perfil | `profiles/generic/`, `gamepal/profiles/scaffold.py` | `game-pal new-profile` crea un perfil válido |
| Detección del juego abierto entre los perfiles instalados | `gamepal/autodetect.py:91` | Solo reconoce juegos que tienen perfil |

### 2.2 Lo que está acoplado a un juego o lo da por supuesto

**A. Un juego sin perfil es «el perfil genérico», y eso se queda corto.**

- Sin perfil no se captura nada hasta que el jugador elige una ventana a mano: el perfil genérico no declara proceso ni título (`profiles/generic/profile.yaml`), `daemon.target()` devuelve un objetivo vacío (`gamepal/daemon.py:791`) y el vigilante no hace nada (`gamepal/perception/watcher.py:151`).
- game-pal no sabe **a qué** se juega: el modelo recibe «Genérico» como nombre del juego al pedir palabras clave (`gamepal/assistant.py:366`) y el prompt del perfil genérico no nombra el juego (`profiles/generic/prompts/advisor.md`).
- La ventana elegida es una sola para todo (`window_title` en `gamepal/config.py:283`), no una por juego.
- El conocimiento y la memoria se guardan por id de perfil (`gamepal/knowledge/service.py:88`, `gamepal/memory.py`): todos los juegos sin perfil comparten `generic.sqlite` y la misma memoria, y las fuentes de uno contaminan las respuestas de otro.
- Sin pantallas declaradas no se interpreta nada (`gamepal/perception/screens.py:44`): no hay avisos por su cuenta ni lectura con el modelo de visión, salvo la captura que acompaña a algunas preguntas.
- La detección solo recorre perfiles (`detect_game`, `gamepal/autodetect.py:91`); no hay noción de «esto es un juego» ni se consultan Steam u otros lanzadores. Las rutas de instalación son literales de Steam escritas en cada perfil (`game.install_paths`).

**B. Conocimiento pensado para la wiki de Stardew.**

- Las fichas al momento solo funcionan con MediaWiki y construyen la dirección de la página suponiendo que la API cuelga de `/mediawiki/` (`gamepal/knowledge/lookup.py:212`), que es como está montada la wiki de Stardew. En Fandom, wiki.gg o Wikipedia (`/api.php`, `/w/api.php`) el enlace sale mal.
- Solo se buscan títulos exactos o casi exactos; no se usa el buscador de la wiki.
- La traducción de nombres (`translate`, `lookup.py:131`) supone que existe una wiki en inglés enlazada con la del idioma del juego.
- Por defecto las fichas solo se buscan con perfiles incluidos (`wiki_lookup: bundled`, `gamepal/config.py:252`): un perfil hecho por el jugador se queda sin ellas.
- No hay búsqueda web ni descubrimiento de fuentes: el perfil genérico no trae ninguna y el jugador tiene que encontrar y pegar las direcciones.

**C. Datos exactos: en la práctica, el módulo de cultivos de Stardew dentro del núcleo.**

- `gamepal/reference.py` se presenta como genérico, pero sus textos y sus cuentas son de Stardew: estaciones (`SEASON_NAMES`, línea 29), espalderas, riego, «isla Jengibre», la profesión Agricultor, precios en «g», beneficio por semilla y plan de cosecha (`TEXT`, línea 33; `_row`, línea 388).
- El calendario del perfil (`Calendar`, `gamepal/profiles/model.py:166`) solo sabe de estaciones de N días, y el día de hoy se lee de un hecho del guardado con la forma exacta que emite el lector de Stardew (`gamepal/daemon.py:663`).
- `scripts/stardew_reference.py` genera esas tablas; `docs/profiles.md` documenta los campos de cultivos como si fueran del formato general.

**D. Estado de la partida con tipos de dato de los dos juegos incluidos.**

- `gamepal/evidence/service.py:31` (conjuntos `boons`, `keepsakes`, `weapons`, `gods`, `bosses`), `:272` (un objeto es bendición si su id acaba en «Boon») y `:285` (busca en el conjunto `boons`).
- `gamepal/evidence/ledger.py:32` (`KIND_ORDER` con arma, aspecto, recuerdo, bendición, martillo, arcana…).
- `ui/src/components/GameState.tsx:8` y `:18`: grupos y estadísticas fijos (bendiciones, arcanas, habilidades, amistades, dinero, suerte, mina más profunda…) y sus traducciones `state.*` en `ui/src/i18n.ts`. Un tipo de dato que no esté en esa lista **no se muestra**.

**E. Prompts y heurísticas.**

- El prompt común habla de «cultivos, árboles, hierbajos, personajes, menús» (`gamepal/assistant.py:317`) y pide «que lo señale con el cursor» (`RULES`, línea 123), dos supuestos de Stardew. También nombra el bloque `<calendario>`.
- Las tareas incluidas son de un tipo de juego concreto: `boss_briefing`, `suggest_keepsake`, `run_summary` (`gamepal/assistant.py:52`).
- «¿La pregunta habla de lo que se ve?», las palabras vacías y las continuaciones solo existen en español e inglés (`_ABOUT_SCREEN` línea 102, `STOPWORDS` línea 117, `FOLLOW_UP_*`).

**F. Interfaz.**

- El primer paso del asistente (`GameStep`, `ui/src/pages/Setup.tsx:41`) es un desplegable de perfiles y otro de ventanas. Con el genérico solo dice «dile qué ventana mirar» (`Setup.tsx:121`, texto `setup.game.generic`). No pregunta a qué se juega.
- La página Juego (`ui/src/pages/Game.tsx`) elige perfil y prueba señales. Importar, crear y editar perfiles desde la GUI, previstos en `docs/spec.md` §6, no existen: la API solo lista, lee, prueba y confía (`gamepal/gui_server/app.py:424`–`462`, `:846`). Crear un perfil es solo `game-pal new-profile`.

**G. Pruebas y documentos.**

- `tests/test_stardew.py` y `tests/test_grounding.py` son de Stardew y deben seguir siéndolo (son la red de seguridad de esa integración). `tests/test_reasoning.py` y `tests/test_permissions.py` usan su perfil como ejemplo.
- Casi todas las demás pruebas de percepción, evidencia y asistente usan el perfil `hades-2` como «un perfil con pantallas» (`tests/test_classifier.py`, `test_vision_screens.py`, `test_assistant_overlay.py`, `test_evidence.py`…).
- `tests/test_gui_server.py:72` y `tests/test_config_profiles.py:111` fijan la lista exacta de perfiles incluidos.
- No hay ninguna prueba del recorrido «juego sin perfil» de principio a fin.
- `README.md` y `docs/spec.md` §5.4 describen el producto por sus dos perfiles.

**H. Hades II.** El perfil viene incluido y tiene pruebas con datos sintéticos, pero la fase 1 solo se afinó jugando a Stardew. Conviene tratarlo como no verificado hasta probarlo con el juego (decisión 11).

### 2.3 Lo que ya cambia en esta rama

Dos refactorizaciones pequeñas, sin cambio de comportamiento y con las pruebas en verde:

- Los nombres de las tiendas de Stardew (Pierre, JojaMart, carrito ambulante…) salen de `gamepal/reference.py` y pasan a la tabla del perfil (`places:` en `profiles/stardew-valley/reference/crops.yaml`, generado por `scripts/stardew_reference.py`). El núcleo ya solo lee `places` de cada tabla.
- El id del perfil genérico es una constante (`GENERIC_PROFILE_ID` en `gamepal/profiles/model.py`) en vez de un literal repetido en `config.py` y `daemon.py`.

## 3. Arquitectura propuesta

### 3.1 Separar «juego» de «perfil»

Hoy la unidad es el perfil. La fase 2 introduce el **juego** como unidad propia:

- Un **juego** es lo que el jugador tiene abierto: un id estable (`steam-413150`, `exe-hollow_knight`, o un nombre que le pone el jugador), su nombre visible, de dónde se supo (Steam, otro lanzador, elegido a mano), su proceso, su carpeta de instalación y los ajustes que hoy son globales: ventana, idioma del juego, carpeta de guardados.
- Un **perfil** es conocimiento sobre un juego: pantallas, vocabulario, fuentes, prompts, plugin. Un juego puede tener perfil o no.
- Conocimiento, memoria y estado se guardan **por juego**, no por perfil. Dos juegos sin perfil dejan de mezclarse.

Los juegos conocidos se guardan en la configuración local (un registro `games`). Lo que hoy hay en `generic.sqlite` se conserva como «sin clasificar» y se ofrece asignarlo a un juego.

### 3.2 Cuatro niveles de soporte

Cada juego está en un nivel, y la GUI lo dice con claridad para que el jugador sepa qué esperar:

| Nivel | Qué tiene | Qué hace game-pal |
| --- | --- | --- |
| 0 · Sin perfil | Solo el nombre del juego | Lee la pantalla (OCR), manda la captura al modelo con visión si lo hay, responde con lo que el modelo sabe y con lo que encuentre en las fuentes aceptadas. Avisa de que puede equivocarse en los detalles. Sin avisos por su cuenta |
| 1 · Perfil de datos | Identidad, wikis, prompt del juego, vocabulario sacado de los títulos de la wiki | Lo anterior, más fichas al momento, mejor corrección del OCR y un tono propio. Se puede generar solo |
| 2 · Perfil con pantallas | Señales y extracción | Reconoce momentos (una elección, una tienda) y puede avisar por su cuenta |
| 3 · Integración profunda | Plugin de guardado, tablas de datos exactos, cuentas propias | Sabe el estado real de la partida y da cifras exactas. Stardew Valley es el ejemplo |

El trabajo de la fase 2 es que el nivel 0 sea útil, que subir al 1 sea automático y que el 2 y el 3 se puedan compartir.

### 3.3 Detección de cualquier juego

Por orden, y parando en el primero que acierta:

1. **Perfiles instalados**, como hoy (proceso o título de ventana).
2. **Bibliotecas de los lanzadores.** game-pal lee en local, sin red y en solo lectura, qué juegos hay instalados y dónde; si el ejecutable de una ventana abierta está dentro de una de esas carpetas, ya sabe qué juego es y cómo se llama.
   - **Steam** (los tres sistemas): `libraryfolders.vdf` y los `appmanifest_*.acf` de cada biblioteca dan id, nombre y carpeta. Raíz en Windows por el registro o `Program Files (x86)/Steam`; en macOS `~/Library/Application Support/Steam`; en Linux `~/.steam/steam`, `~/.local/share/Steam` y el Flatpak. Con Proton el proceso es de Wine, pero el ejecutable sigue bajo `steamapps/common`, y en Linux el id también está en el entorno del proceso.
   - **Epic Games** (manifiestos `.item`), **GOG Galaxy** (registro de Windows), **Heroic** y **Lutris** en Linux (sus ficheros de configuración). **Xbox/Game Pass**, Battle.net, EA y Ubisoft, más adelante y a demanda.
   - Las rutas exactas de cada lanzador hay que verificarlas al implementar; aquí solo se fija el método.
3. **Heurística de ventana.** Una ventana en primer plano, grande, que no es de un navegador, un editor ni una app conocida (lista de exclusión) es candidata. game-pal **pregunta** una vez («¿Estás jugando a X?») y lo recuerda. Nunca empieza a capturar por su cuenta una ventana que no ha identificado como juego: es lo que protege el principio de capturar solo el juego.
4. **A mano**, como hoy, pero poniéndole nombre al juego: sirve para emuladores, juegos en el navegador o en la nube.

El perfil gana un campo opcional `game.ids` (`steam: [413150]`, `gog`, `epic`) para casar con la biblioteca sin depender del nombre del ejecutable, y las rutas de instalación literales dejan de hacer falta cuando el lanzador ya dice dónde está el juego.

### 3.4 De dónde saca el conocimiento

En capas, de la más barata a la más cara:

1. **Lo que el modelo ya sabe**, con el nombre real del juego en el prompt y la instrucción de decir cuándo no está seguro.
2. **Wikis descubiertas por game-pal.** Con el nombre (y el id de Steam si lo hay) se buscan candidatas en sitios conocidos: la wiki oficial si existe, `*.wiki.gg`, `*.fandom.com` y Wikipedia. Wikidata puede servir de índice (relaciona el id de Steam con la wiki y con PCGamingWiki); hay que verificarlo al implementar. El resultado se **propone** al jugador («He encontrado estas wikis de X. ¿Las uso?») y se acepta con un clic.
3. **MediaWiki de verdad genérico.** Localizar `api.php` (rutas habituales o el enlace que publica la propia página), preguntar a la wiki cómo son sus direcciones (`siteinfo`) en vez de suponerlo, y usar su buscador además de los títulos exactos. Con eso las fichas al momento funcionan en Fandom, wiki.gg y Wikipedia igual que hoy en la de Stardew.
4. **PCGamingWiki** para saber dónde guarda cada juego sus partidas y su configuración: es lo que permitiría proponer la carpeta de guardados sin que nadie la escriba.
5. **Lo que aporta el jugador**: direcciones y ficheros (ya existe) y lo que pide recordar («recuerda que…», ya existe en la memoria).
6. **Búsqueda web**, como pieza enchufable y opcional (decisión 6): la del propio proveedor en la nube cuando el jugador razona en la nube, o un buscador con clave o propio (Brave, SearXNG). Nunca raspando buscadores.

Lo que sale del equipo en cada capa se enseña en Actividad, como hoy las peticiones a modelos.

### 3.5 Ver sin perfil

Sin pantallas declaradas, el OCR solo no basta en juegos con poco texto. Propuesta: en un juego de nivel 0 o 1, si hay un modelo con visión, **la captura acompaña por defecto a las preguntas razonadas**, no solo a las que parecen hablar de la pantalla (decisión 12). Las capturas a la nube siguen dependiendo de `cloud.allow_images`. Los avisos por su cuenta siguen siendo cosa de los perfiles con pantallas.

### 3.6 Cómo nacen los perfiles nuevos

- **A mano.** Lo que hay (`game-pal new-profile`, `docs/profiles.md`) más lo que la spec prometía en la GUI: crear, editar con validación e importar una carpeta.
- **Generados.** «Crear perfil para este juego» parte de lo que game-pal ya sabe: identidad (de la detección), fuentes y fichas (del descubrimiento de wikis), vocabulario (de los títulos de la wiki) y un prompt de plantilla. Todo eso es determinista y no necesita modelo. Las **pantallas** se proponen con ayuda: el jugador pasa por dos o tres pantallas, game-pal propone señales a partir del texto leído (con el modelo si lo hay) y el jugador las comprueba con el botón Probar que ya existe. Un perfil generado es solo datos, nunca lleva plugin, queda como borrador del jugador y se marca como generado.
- **De la comunidad.** Un repositorio público de perfiles con un índice (id, nombre, ids de tienda, versión, hash, si lleva plugin). game-pal descarga el índice entero —así no dice a nadie a qué se juega—, casa por id de tienda y ofrece instalar. Los perfiles de solo datos se instalan con un clic; los que llevan `plugin.py` siguen pasando por la confianza por hash que ya existe. El repositorio valida cada aportación con `game-pal profiles` en su CI.

### 3.7 Qué queda para las integraciones profundas

Siguen existiendo y siguen siendo lo que da las mejores respuestas, pero **viven enteras en su perfil**:

- Las cuentas de cultivos (plan de cosecha, beneficio por semilla, textos de espalderas y riego) salen de `gamepal/reference.py` y pasan al plugin de Stardew por una interfaz nueva junto a `SaveReader` (un `GroundingHook`: dada la pregunta, lo que se ve y el estado, devuelve hechos ya calculados).
- En el núcleo queda un motor de tablas genérico: filas con nombres por idioma y campos que la propia tabla etiqueta, sin saber qué es un cultivo.
- Los tipos de dato del estado de la partida (grupos, orden, etiquetas por idioma) los declara el perfil; `ledger.py`, `evidence/service.py` y `GameState.tsx` dejan de tener listas fijas, y un tipo desconocido se muestra en un grupo general en vez de ocultarse.
- Las tareas de los avisos se quedan con nombres neutros en el núcleo (`compare_options`, una genérica) y las de un tipo de juego concreto van en los perfiles que las usan.

La regla que resume la fase: **en `gamepal/` y en `ui/src/` no aparece el nombre ni el vocabulario de ningún juego**, y una prueba lo comprueba.

## 4. Decisiones

El 24 de diciembre de 2026 se aprobaron todas con su recomendación. Las marcadas con ★ condicionan el primer hito.

1. ★ **Numeración de hitos.** `docs/spec.md` §10 ya usa M8–M12 para otras cosas (Acertar, Distribuir, Más juegos, Recordar la partida, Compartir). *Recomendación:* que «cualquier juego» ocupe M8–M13 como se propone abajo; «Acertar» se reparte entre M10 y M12, «Más juegos» y el catálogo de «Compartir» quedan absorbidos, y Distribuir, Recordar la partida y el panel remoto pasan a M14–M16. La spec ya lo recoge en su §10.
2. ★ **Juego y perfil como cosas distintas**, con conocimiento y memoria por juego. *Recomendación:* sí; es lo que hace útil el nivel 0 y evita mezclar juegos. Lo ya guardado como genérico se conserva como «sin clasificar».
3. ★ **Captura automática de una ventana no identificada.** *Recomendación:* automática solo si el juego se identifica por un perfil o por la biblioteca de un lanzador; si es por heurística, preguntar una vez y recordarlo.
4. ★ **Qué lanzadores entran primero.** *Recomendación:* Steam en los tres sistemas en M8; Epic, GOG, Heroic y Lutris en M11; el resto a demanda.
5. **Consentimiento para descargar conocimiento de un juego nuevo.** *Recomendación:* proponer y aceptar con un clic, nunca descargar solo. Las fichas al momento se permiten sin tocar la configuración en las wikis que game-pal descubre en una lista corta de sitios conocidos (wiki.gg, fandom.com, wikipedia.org); para cualquier otra sigue haciendo falta `wiki_lookup: all`.
6. **Búsqueda web.** *Recomendación:* fuera de los primeros hitos; después, opcional y enchufable (M13), empezando por la búsqueda del propio proveedor en la nube y por un buscador con clave del jugador. Sin raspar buscadores.
7. **Licencias de los datos de wikis.** *Recomendación:* lo descargado se queda en el equipo del jugador; los perfiles del repositorio y de la comunidad no incluyen datos copiados de wikis salvo con su licencia y atribución (como ya hacen las tablas de Stardew, CC BY-NC-SA). PCGamingWiki, solo consultada, no redistribuida.
8. **Dónde van las cuentas de cultivos de Stardew.** *Recomendación:* al plugin del perfil mediante `GroundingHook`, en un hito propio (M10) y con `tests/test_grounding.py` intacto como red de seguridad. La alternativa es dejarlas en el núcleo y aceptar la excepción.
9. **Quién genera los perfiles.** *Recomendación:* lo determinista (identidad, wikis, vocabulario) sin modelo; las pantallas, con el modelo que el jugador ya tenga y siempre como borrador que él revisa. Nunca se genera un plugin.
10. **Catálogo de la comunidad.** *Recomendación:* repositorio aparte (`game-pal-profiles`), índice con hashes, instalación con un clic para perfiles de solo datos y confianza expresa para los que llevan plugin. Se consulta al abrir el catálogo o, si el jugador lo activa, al detectar un juego sin perfil.
11. **Hades II.** *Recomendación:* marcarlo como «sin verificar con el juego» en la GUI y el README hasta probarlo, o verificarlo dentro de M10, que ya toca su evidencia.
12. **Captura por defecto en juegos sin perfil.** *Recomendación:* sí cuando el modelo con visión es local o está en la red del jugador; a la nube, solo con `cloud.allow_images`, como hoy. Ajustable, porque añade latencia.
13. **Idiomas de las heurísticas** (preguntas sobre la pantalla, continuaciones). *Recomendación:* mantener español e inglés en la fase 2; en otros idiomas, mandar la captura siempre que haya visión en vez de adivinar.
14. **Versión del esquema de perfiles.** Los campos nuevos (`game.ids`, tipos de estado, tablas genéricas) cambian el esquema. *Recomendación:* añadirlos como opcionales y mantener válidos los perfiles actuales; solo subir `version` si algo deja de leerse igual.

## 5. Plan por hitos

Un PR por hito contra `main`, como en la fase 1. Cada hito deja Stardew funcionando igual y sus pruebas en verde.

### M8 · Cualquier juego, sin perfil

El primero ya da valor: abrir un juego cualquiera de Steam y preguntar.

- Registro de juegos y datos por juego (ventana, idioma, conocimiento, memoria). Migración de lo guardado como genérico.
- Detección por la biblioteca de Steam en Windows, macOS y Linux; heurística de ventana con pregunta; nombre a mano.
- El nombre real del juego llega a los prompts; el prompt común pierde los supuestos de Stardew («cultivos, árboles…», «señálalo con el cursor»).
- Captura por defecto con las preguntas en juegos sin perfil cuando hay visión (decisión 12).
- Paso «Juego» del asistente y página Inicio: «abre tu juego», lista de lo detectado con su nivel de soporte, confirmar.
- El aviso al reconocer el juego dice su nombre también sin perfil.

*Terminado cuando:* con un juego de Steam sin perfil, game-pal lo identifica por su nombre sin tocar ajustes y responde a una pregunta sobre lo que se ve usando la captura; el conocimiento y la memoria de dos juegos sin perfil no se mezclan; hay pruebas con bibliotecas de Steam sintéticas de los tres sistemas y una prueba del recorrido completo sin perfil; Stardew se sigue detectando y respondiendo igual. Probado a mano en al menos un sistema, e indicado cuáles quedan sin probar.

### M9 · Saber de cualquier juego

- Descubrimiento de wikis por nombre e id, propuesto al jugador.
- MediaWiki genérico: localizar la API, direcciones según `siteinfo`, buscador de la wiki. Arregla el enlace que hoy solo vale para la wiki de Stardew.
- Fichas al momento permitidas en las wikis descubiertas de sitios conocidos (decisión 5).
- Vocabulario desde los títulos de la wiki aceptada.
- Consulta a PCGamingWiki para proponer la carpeta de guardados (solo informativo hasta que haya lector).

*Terminado cuando:* para cinco juegos de géneros distintos sin perfil (por ejemplo Hollow Knight, Baldur's Gate 3, Factorio, Elden Ring y Balatro) game-pal propone al menos una wiki válida y responde una pregunta citando una ficha; nada se descarga antes del clic; las pruebas usan respuestas grabadas, sin red; las fichas de Stardew siguen saliendo igual.

### M10 · Un núcleo sin juegos concretos

- `GroundingHook` en los plugins; las cuentas de cultivos pasan al perfil de Stardew; motor de tablas genérico en el núcleo.
- Tipos de estado, orden y etiquetas declarados por el perfil; `GameState.tsx`, `ledger.py` y `evidence/service.py` sin listas fijas; los tipos desconocidos se muestran.
- Tareas de aviso con nombres neutros; las específicas, en sus perfiles.
- `game.ids` en el esquema de perfiles y en los dos perfiles incluidos.
- Prueba que falla si en `gamepal/` o `ui/src/` aparece el nombre o el vocabulario de un juego incluido.
- Verificación de Hades II con el juego, o marca de «sin verificar» (decisión 11).

*Terminado cuando:* esa prueba está en verde; `tests/test_grounding.py`, `tests/test_stardew.py` y `tests/test_evidence.py` pasan con las mismas afirmaciones sobre las respuestas; las respuestas de Stardew con una partida real no cambian; los perfiles actuales siguen siendo válidos.

### M11 · Perfiles desde la GUI y generados

- Página Juego: crear, editar con validación en línea e importar una carpeta.
- «Crear perfil para este juego»: identidad, fuentes, vocabulario y prompt generados; asistente de pantallas con propuesta de señales y el botón Probar.
- Más lanzadores: Epic, GOG, Heroic y Lutris.
- `docs/profiles.md` reescrito alrededor de los cuatro niveles.

*Terminado cuando:* desde la GUI, sin terminal ni editor, se crea un perfil de nivel 1 para un juego sin perfil en menos de cinco minutos y pasa `game-pal profiles` sin avisos; con el asistente se declara al menos una pantalla que el botón Probar reconoce; los cuatro lanzadores tienen pruebas con datos sintéticos.

### M12 · Perfiles de la comunidad

- Repositorio de perfiles con índice, validación en su CI y guía para contribuir.
- En game-pal: ver el catálogo, instalar, actualizar y quitar; aviso de «hay un perfil para este juego» al detectarlo; flujo de confianza para plugins.
- Conjunto de evaluación por perfil (capturas y preguntas con su respuesta esperada), que era parte del antiguo «M8 · Acertar».

*Terminado cuando:* un perfil publicado en el repositorio se instala desde la GUI en otro equipo con un clic, se verifica por hash y, si lleva plugin, no se ejecuta hasta confiar en él; el índice se descarga entero y no se envía el nombre del juego a ningún sitio.

### M13 · Búsqueda web (opcional)

- Interfaz de buscador enchufable; primera implementación según la decisión 6.
- Solo se usa si el jugador la activa, por juego, y cada consulta aparece en Actividad.

*Terminado cuando:* con la búsqueda activada, una pregunta que ni el modelo ni las wikis cubren se responde citando la página encontrada; desactivada, no sale ninguna petición de búsqueda (comprobado con una prueba).

### Después

Lo que ya estaba previsto y no depende de esto: distribución (notarización, Authenticode, MSIX, Flatpak, actualizador), historial y resumen de partidas, y panel remoto.

## 6. Riesgos

| Riesgo | Mitigación |
| --- | --- |
| Capturar por error una ventana que no es un juego | Automático solo con juego identificado por perfil o lanzador; lo demás, con pregunta (decisión 3) |
| El modelo sin perfil inventa detalles del juego | El prompt lo dice con claridad, se prioriza lo citado de fuentes, y la GUI muestra el nivel de soporte |
| Wikis con protección contra bots o sin API | Se dice tal cual (ya se hace con el error 403) y se ofrece otra candidata o pegar una dirección |
| Formatos de biblioteca de los lanzadores cambian | Lectores pequeños y aislados por lanzador, con pruebas sintéticas; si uno falla, se cae a la heurística |
| Sacar las cuentas de Stardew del núcleo rompe respuestas afinadas | Hito propio, `tests/test_grounding.py` intacto y comparación con una partida real antes de fusionar |
| Perfiles de terceros con mala intención | Solo datos por defecto, esquema estricto, sin regex peligrosas (ya existe), plugins solo con confianza por hash |
| Latencia por mandar siempre la captura | Ajustable; la captura va reducida como hoy; medir antes de dejarlo por defecto |
