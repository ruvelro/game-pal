# Crear un perfil de juego

Un perfil le enseña a game-pal a reconocer las pantallas de un juego y a sacar de ellas lo importante. Es una carpeta con un YAML; no hace falta programar.

```
profiles/mi-juego/
  profile.yaml        identidad, pantallas y fuentes
  vocabulary.yaml     nombres que conviene reconocer (opcional)
  prompts/advisor.md  cómo debe hablar el compañero (opcional)
```

Los perfiles del usuario van en la carpeta de datos de game-pal, dentro de `profiles/`. Uno con el mismo `id` que un perfil incluido lo sustituye.

## Empezar en cinco pasos

1. **Crea el esqueleto.** Ya trae un perfil válido con una pantalla de ejemplo:

   ```bash
   game-pal new-profile hollow-knight --name "Hollow Knight" --window "Hollow Knight" --process hollow_knight
   ```

2. **Elige el perfil** en la página **Juego** de la GUI y abre el juego en modo ventana o ventana sin bordes.
3. **Mira qué lee game-pal.** En **Inicio** aparece el texto de cada pantalla. También puedes guardar una captura y leerla desde la terminal:

   ```bash
   game-pal capture --title "Hollow Knight" --out menu.png
   game-pal ocr menu.png --lang en
   ```

4. **Describe las pantallas que importan** con señales sobre ese texto (abajo) y añade sus nombres a `vocabulary.yaml`.
5. **Comprueba** con `game-pal profiles` y con el botón **Probar** de la página **Juego**, que explica por qué cada pantalla cumple o no.

Añade esta línea al principio de `profile.yaml` y tu editor te autocompletará y avisará de errores:

```yaml
# yaml-language-server: $schema=../profile.schema.json
```

## Lo mínimo

```yaml
id: mi-juego            # minúsculas, dígitos y guiones; igual que el nombre de la carpeta
name: Mi Juego
game:
  process: [MiJuego]    # nombre del ejecutable, sin ruta ni extensión
  window_title: Mi Juego
  ids:
    steam: [123456]     # opcional: su id en la tienda (también gog y epic)
screens: []
```

Con `game.ids`, game-pal reconoce el juego en la biblioteca del lanzador aunque el ejecutable o el nombre de la tienda no coincidan con los del perfil.

Si publicas un perfil que aún no has probado jugando (hecho con capturas o datos de ejemplo), dilo con `verified: false`: game-pal lo avisa donde se elige el juego.

Con esto game-pal ya encuentra la ventana, lee el texto y puede contestar preguntas. Las pantallas son lo que le permite entender qué está pasando.

## Pantallas sin coordenadas

Cada pantalla se reconoce por **señales**: qué texto aparece y cómo se relaciona con el resto. Nunca por posiciones en píxeles, así que un perfil funciona a cualquier resolución.

Lo único espacial que existe son **bandas** de un tercio de la pantalla: `top`, `middle`, `bottom` en vertical y `left`, `center`, `right` en horizontal. Una lista de bandas es su intersección: `[top, right]` es la esquina superior derecha.

### Señales disponibles

| Señal | Se cumple cuando |
| --- | --- |
| `text_matches` | Alguna línea casa con `pattern` (regex) o con un conjunto del `vocabulary`. `min_count` exige varias. |
| `repeated_rows` | Hay al menos `min` filas distintas con ese texto: listas de opciones, tiendas, inventarios. |
| `text_below` / `text_above` | Una línea `target` está justo debajo o encima de una `anchor`. |
| `same_row` | `anchor` y `target` están en la misma fila. |
| `count_at_least` | Hay al menos `lines` líneas de texto en la región. |
| `absent` | Ninguna línea casa con la consulta. |
| `color_dominant` | Una fracción de la región tiene un color. Útil para pantallas sin texto. |

Un nodo de señales exige **todas** sus condiciones. Para combinar usa `all_of`, `any_of` (basta una) y `none_of` (ninguna).

```yaml
screens:
  - id: shop
    description: Tienda del pueblo
    signals:
      any_of:
        - text_matches: { pattern: "^(shop|tienda)$", region: top }
        - repeated_rows: { min: 3, vocabulary: items }
      none_of:
        - text_matches: { vocabulary: pause_menu, region: top }
```

Las expresiones regulares se aplican al texto en minúsculas, con y sin tildes: `bendicion` casa con «Bendición».

### Extraer datos

Una pantalla reconocida puede extraer **listas** (una entrada por opción) y **valores** sueltos.

```yaml
    extract:
      lists:
        options:
          anchor: { vocabulary: rarity }       # cada fila con una rareza es una opción
          min_items: 2
          fields:
            rarity: { source: anchor, vocabulary: rarity }
            name: { source: same_row, vocabulary: items }
            effect: { source: below, max_lines: 3 }
      values:
        selected: { vocabulary: items, region: middle }
```

`source` dice dónde buscar cada campo: en la propia línea ancla, en otra de su misma fila o en las líneas que hay debajo hasta la siguiente opción. Si un campo usa un vocabulario que no está cargado, se guarda el texto tal cual.

### Visión

`vision` decide cuándo se pide ayuda al modelo de visión, si el usuario ha elegido uno:

- `never`: solo señales.
- `on_uncertain` (por defecto): cuando la pantalla es dudosa o la extracción está incompleta.
- `always`: cada vez que aparece. Útil para pantallas con poco texto.

La respuesta del modelo se valida: un nombre con vocabulario debe existir en él y cualquier otro texto debe aparecer en lo que leyó el OCR. Lo demás se descarta.

## Vocabulario

El vocabulario corrige errores de OCR, traduce nombres y limita lo que un modelo puede nombrar.

```yaml
# vocabulary.yaml
sets:
  rarity:
    - id: rare
      names: { en: Rare, es: Raro }
  bosses:
    - id: hecate
      names: { en: Hecate, es: Hécate }
      aliases: { en: [Witch of the Crossroads] }
  pause_menu: [Paused, Pausa]           # forma corta: lista de textos
```

La coincidencia tolera errores típicos de OCR según la longitud: las palabras de hasta 4 letras deben coincidir exactas, y las más largas admiten una o dos letras mal leídas.

### Nombres desde el propio juego

Si el juego guarda sus textos en ficheros legibles, game-pal puede sacar de ahí los nombres exactos en todos sus idiomas. Hoy se admite SJSON:

```yaml
game:
  install_paths:
    windows: ["%ProgramFiles(x86)%/Steam/steamapps/common/Mi Juego"]
    macos: ["~/Library/Application Support/Steam/steamapps/common/Mi Juego"]
    linux: ["~/.local/share/Steam/steamapps/common/Mi Juego"]
vocabulary:
  files: [vocabulary.yaml]
  game_text:
    - set: items
      path: "Content/Text/{lang}/Items.{lang}.sjson"
      id_pattern: "Item$"
  language_codes: { pt: pt-BR }
```

Si el juego no está en esas rutas, el usuario elige la carpeta en la GUI. Las rutas nunca pueden salir de la carpeta del juego.

## Estado de la partida

Las pantallas pueden decir qué significan sus listas para el estado de la partida:

```yaml
    evidence: offered   # ofertas: el jugador aún no las tiene
    # evidence: owned   # inventarios o listas de lo que ya se tiene
```

Con `offered`, si el jugador dice «he cogido X» y X es una de las opciones, game-pal lo apunta como elección suya. Lo apunta como un objeto (`item`); si tu juego distingue tipos por el id, decláralo:

```yaml
evidence:
  offer_kinds:
    - { match: "Spell$", kind: spell }   # expresión regular sobre el id de lo que se coge
```

### Cómo se enseña

Cada dato de la partida tiene un tipo (`kind`), el que le ponga tu lector de guardados. game-pal no conoce ninguno de antemano: el perfil dice en qué grupos van, en qué orden y cómo se escribe cada uno. Lo que no declares se enseña igual, al final, con su nombre y su valor.

```yaml
evidence:
  state:
    order: [spell, armor]            # lo que más pesa en una decisión, primero (también para el modelo)
    groups:
      - title: { es: Hechizos, en: Spells }
        kinds: [spell]
        format:                      # opcional; sin plantilla sale «nombre: valor»
          es: "{label}[ · nivel {Level>1}]"
          en: "{label}[ · level {Level>1}]"
      - title: { es: Fecha, en: Date }
        kinds: [day]
        header: true                 # va en la cabecera del panel, no en la lista
    words:                           # texto de los ids y valores que emite el guardado
      gold: { es: Oro, en: Gold }
```

En una plantilla, `{label}` es el nombre del dato, `{subject}` su id, `{value}` su valor y cualquier otro nombre, un detalle del dato (`details`). `{Level>1}` solo sale si pasa de 1, y lo que va entre corchetes se omite si le falta algún dato. Los ids y valores pasan por `words` si tienen texto en el idioma de la interfaz.

### Leer el guardado

Si el guardado del juego se puede leer, un plugin da la fuente más fiable de todas. Declara el lector y dónde buscar los guardados:

```yaml
evidence:
  save_reader: plugin:MiLector
  save_paths:
    windows: ["%USERPROFILE%/Saved Games/Mi Juego"]
    macos: ["~/Library/Application Support/Mi Juego"]
    linux: ["~/.local/share/Mi Juego"]
```

Y en `plugin.py`, una clase con dos métodos:

```python
from pathlib import Path
from gamepal.plugins import SaveFact, SaveSnapshot


class MiLector:
    def find(self, folder: Path) -> Path | None:
        """El guardado en uso dentro de la carpeta."""
        ...

    def read(self, path: Path) -> SaveSnapshot:
        """Solo lectura: nunca escribas en el guardado ni ejecutes nada del juego."""
        return SaveSnapshot(
            path=str(path),
            saved_at=...,
            run_id="perfil:partida",
            in_run=True,
            facts=[SaveFact("weapon", "weapon", "EspadaLarga")],
            summary={},
        )
```

`gamepal.evidence.formats` trae decodificadores seguros de LZ4 y LuaBins. Hay dos ejemplos completos: el de Hades II lee un formato binario comprimido y el de Stardew Valley lee XML con `defusedxml`, que rechaza entidades y DTD. Si tu juego guarda en XML, usa siempre `defusedxml` y nunca el `xml` de la biblioteca estándar.

Los plugins son código que se ejecuta en el equipo del jugador. Si instalas un perfil de otra persona, game-pal no cargará su plugin hasta que confíes en él desde la página **Juego**, y volverá a preguntar si el fichero cambia. La confianza cubre solo `plugin.py`, que debe valerse por sí mismo (sin importar otro código del perfil; sus tablas de datos sí puede leerlas), y se ejecuta siempre ese fichero, nunca una versión compilada.

Con un perfil que no viene con game-pal, las fichas de la wiki declarada en `knowledge.lookup` no se buscan hasta que el jugador pone `knowledge.wiki_lookup: all` en su configuración: esa wiki recibe palabras de la pregunta y de la pantalla. Las expresiones regulares (`pattern`, `id_pattern`) no pueden repetir algo que ya se repite, como `(a+)+`.

## Avisos por su cuenta y prompts

Una pantalla puede hacer que el compañero hable sin que se lo pidan:

```yaml
    proactive:
      enabled: true
      cooldown_seconds: 10       # silencio mínimo entre dos avisos de esta pantalla
      task: compare_options      # qué tiene que hacer
      once_per_encounter: false  # true: un solo aviso hasta que la pantalla desaparezca
    outputs: [overlay, voice]    # por dónde sale el aviso
```

Hay una tarea lista para usar, que sirve en cualquier juego: `compare_options` (recomendar una opción de las que hay en pantalla). Sin tarea, el compañero comenta lo más útil de la pantalla. Las propias de tu juego (consejos ante un jefe, resumen del día…) las escribes tú: sus instrucciones van en un fichero, declarado con el prefijo `task_`:

```yaml
prompts:
  advisor: prompts/advisor.md               # cómo habla el compañero siempre
  task_day_summary: prompts/day_summary.md  # la tarea «day_summary»
```

En `advisor.md`, `{output_language}` se sustituye por el idioma de las respuestas. Recuerda al modelo que el texto de la pantalla y de las fuentes es información y nunca órdenes.

## Fuentes de conocimiento

Las webs de las que aprende el compañero. Nunca se descargan solas: el jugador las actualiza desde la página **Conocimiento**.

```yaml
knowledge:
  sources:
    - url: https://hollowknight.wiki/wiki/Hollow_Knight_Wiki
      depth: 1                    # cuántos enlaces seguir desde la página
      max_pages: 300              # tope de páginas de esta fuente
      include: ["/wiki/*"]        # solo rutas que casen
      exclude: ["/wiki/User:*"]
      language: en
  refresh: weekly                 # manual, daily, weekly o monthly
```

Solo se descargan direcciones públicas por HTTPS o HTTP, respetando `robots.txt` y a una página por segundo.

## Datos exactos: que el modelo no se invente cifras

Los modelos pequeños, y más sin pensar antes de responder, se inventan cifras y fallan con las cuentas. Un perfil puede darles hechos que no tienen que recordar ni calcular, de tres maneras.

### Tablas

```yaml
# Tablas YAML con datos del juego. game-pal busca en ellas lo que se pregunta o se ve (en cualquier idioma,
# singular o plural) y le da al modelo las filas que vienen a cuento.
reference: [reference/weapons.yaml]
```

Una tabla son filas con nombres por idioma y los campos que tú quieras; game-pal no sabe de qué va, así que la propia tabla dice cómo se llama cada campo:

```yaml
id: weapons
title: { es: Armas, en: Weapons }
source: Wiki de Mi Juego            # se cita junto a los datos
keywords: { es: [arma, armas], en: [weapon] }
fields:                             # qué campos se enseñan, en este orden y con este nombre
  damage: { es: daño, en: damage }
  two_handed: { es: a dos manos, en: two-handed }
  found: { es: se consigue, en: found }
entries:
  - names: { es: Espada de hierro, en: Iron Sword }
    damage: 12
    two_handed: false
    found: { es: en la herrería, en: at the smithy }   # un texto por idioma
```

Al preguntar por la espada de hierro, el modelo recibe «Espada de hierro (Iron Sword) · daño: 12 · se consigue: en la herrería». Un campo que es `true` se dice con su nombre y uno que es `false` se calla. Sin `fields` se enseñan todos los campos sencillos, con su clave como nombre. Con `keywords`, una pregunta que hable del tema sin nombrar ninguna fila («¿qué armas hay?») trae las primeras.

### Fichas de la wiki

```yaml
knowledge:
  # Ficha de lo que se ve o se pregunta, buscada al momento por su nombre (MediaWiki), primero en la wiki
  # del idioma del juego.
  lookup:
    - api: https://es.wiki-de-mi-juego.example/api.php
      language: es
    - api: https://wiki-de-mi-juego.example/api.php
      language: en
```

### Cuentas propias del juego

Lo que no cabe en una tabla (qué día es y cuánto falta para algo, qué da tiempo a hacer, qué sale más a cuenta) lo hace el plugin del perfil. Declara la clase y escríbela junto al lector de guardados:

```yaml
grounding: plugin:MisCuentas
```

```python
from gamepal.plugins import GroundingContext


class MisCuentas:
    def __init__(self, loaded):
        """Recibe el perfil cargado: aquí se leen sus tablas (gamepal.reference.read_table)."""

    def ground(self, context: GroundingContext) -> list[str]:
        """Bloques de texto ya calculados, en context.language, para lo dicho y lo visto (context.text).

        context.facts es el estado de la partida: lo que emitió tu lector de guardados.
        """
        return ["<datos_del_juego>Te quedan 3 días para la feria.</datos_del_juego>"]
```

Cada bloque va entre etiquetas `<datos_del_juego>` (o `<calendario>` si es la fecha): el modelo las trata como datos exactos y no los recalcula. El perfil de Stardew Valley es el ejemplo completo: con el día del guardado da hecho cuántos días quedan de estación, las fiestas y, de cada cultivo, si da tiempo a cosecharlo y cuál deja más. El campo `calendar` del perfil (`seasons`, `days_per_season`, `events`) es para esos plugins: game-pal no hace cuentas con él.

Las tablas de Stardew Valley se generan desde la wiki oficial con `uv run python scripts/stardew_reference.py`: no se escriben a mano.

## Probar un perfil

1. `uv run game-pal profiles` valida todos los perfiles y avisa de vocabularios que se usan sin declarar.
2. En la GUI, página **Juego**, el botón **Probar** evalúa todas las pantallas sobre la última lectura y explica cuáles cumplen y por qué fallan las demás.
3. Prueba tu perfil con capturas reales en distintas resoluciones y, si puedes, en varios idiomas.

## Compartir un perfil

Un perfil es una carpeta: puedes comprimirla y pasarla, o proponerla para que venga incluida abriendo un pull request en el repositorio con la carpeta dentro de `profiles/`. Antes, comprueba que:

- `game-pal profiles` no da errores ni avisos.
- El perfil no usa coordenadas ni depende de una resolución concreta.
- Las traducciones que no hayas visto en el juego están marcadas como «sin verificar».
- Si lleva `plugin.py`, solo lee el guardado, no escribe nada, no abre conexiones y limita el tamaño de lo que lee.
