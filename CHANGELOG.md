# Cambios

## Sin publicar

- Lo que el overlay dice de sí mismo (activo, apagado, por qué no arranca) sale también en inglés.
- `SHA256SUMS.txt` ya no lleva finales de línea de Windows: `shasum -c` de macOS no encontraba los instaladores de Windows.
- Si un instalador no llega a compilarse, el borrador de versión se crea con los demás y se completa al relanzar el que faltó.

### Cualquier juego, sin perfil (M8)

- game-pal sabe a qué juegas aunque no tenga un perfil para ese juego: reconoce por su nombre los juegos instalados con Steam en Windows, macOS y Linux (también con Proton, Flatpak y Snap) sin que elijas nada.
- Un juego que no viene de Steam se propone cuando su ventana está delante: le pones nombre, lo confirmas con un clic y la próxima vez lo reconoce solo. Una ventana nunca se captura por parecer un juego.
- Cada juego sin perfil guarda su ventana, su idioma, su conocimiento y su memoria: lo que aprende de uno no aparece en otro.
- El modelo recibe el nombre real del juego, y se le pide que diga cuándo no está seguro de un dato en vez de inventarlo.
- Sin perfil, la captura va con cada pregunta si el modelo ve imágenes (se cambia en Modelos › «Mandar la captura con la pregunta»).
- En Inicio, en el asistente y en la página Juego: «Tu juego», con los juegos abiertos y cuánto sabe game-pal de cada uno (sin perfil, perfil de datos, reconoce pantallas, lee la partida).
- Lo que guardaste antes con el perfil genérico (conocimiento y memoria) no se pierde: con un juego sin perfil en uso, «Tu juego» ofrece traerlo a ese juego con un clic. Nunca sustituye el conocimiento que el juego ya tenga.
- Las instrucciones comunes ya no dan por hecho cultivos ni vecinos: lo que era de Stardew Valley está en su perfil.

### Saber de cualquier juego (M9)

- Con un juego sin perfil, «Qué sé de este juego» (página Juego) busca sus wikis por el nombre en Fandom y wiki.gg, y su artículo en Wikipedia, y te las propone. Nada se busca ni se usa hasta que lo pides y lo aceptas.
- En la wiki aceptada game-pal busca al momento la ficha de lo que ves o preguntas y la cita en la respuesta. Si el nombre no es el título de una página, usa el buscador de la propia wiki.
- Los títulos de la wiki aceptada pasan al vocabulario del juego, para corregir lo que lee de la pantalla.
- Puedes añadir cualquier otra wiki pegando una dirección suya: game-pal encuentra su API. Fuera de Fandom, wiki.gg y Wikipedia, las fichas al momento siguen pidiendo `knowledge.wiki_lookup: all`.
- Los enlaces a las fichas salen bien en cualquier wiki, no solo en las que cuelgan las páginas de la raíz.
- «¿Dónde guarda la partida?» consulta PCGamingWiki y te enseña las rutas. Es solo informativo: game-pal no lee esos guardados.
- La comprobación del juego ya no llama «perfil» a un juego que no lo tiene.

### Un núcleo sin juegos concretos (M10)

- game-pal ya no lleva dentro nada propio de un juego: lo que sabía de los dos incluidos vive ahora en sus perfiles, y una prueba impide que vuelva a entrar.
- Las cuentas de Stardew Valley (calendario, fiestas, cuándo se cosecha cada cultivo y cuál deja más) las hace el plugin de su perfil. El modelo recibe exactamente los mismos datos que antes.
- Las tablas de datos exactos sirven para cualquier juego: filas con nombres por idioma y campos que la propia tabla etiqueta (`fields`). Un perfil puede además traer sus propias cuentas con `grounding: plugin:…`.
- El panel «Estado de la partida» enseña lo que declare cada perfil (`evidence.state`: grupos, orden, plantillas y textos). Un dato que el perfil no agrupa ya no se oculta: sale al final.
- Los perfiles pueden declarar el id del juego en la tienda (`game.ids`), para reconocerlo en la biblioteca aunque el nombre no coincida.
- Solo queda una tarea de aviso incluida, que sirve en cualquier juego (`compare_options`); las de un tipo de juego concreto están en el perfil que las usa.
- Hades II se marca como «sin verificar»: su perfil está hecho con datos de ejemplo y aún no se ha comprobado jugando.
- Cambia para quien tenga un perfil propio: las tablas de `reference` con campos de cultivos ya no se calculan solas (ahora se enseñan como una tabla cualquiera), y las tareas `boss_briefing`, `suggest_keepsake` y `run_summary` hay que declararlas en el perfil.
- En el panel de Stardew, el dinero sale sin separador de miles y la pareja en una línea propia.

## 0.1.2

Arreglos de una auditoría completa del proyecto.

### Seguridad y privacidad

- El plugin de un perfil se ejecuta desde el `plugin.py` en el que se confió: un `.pyc` incluido en el perfil ya no puede colarse.
- Una captura de pantalla no sale del equipo si no lo has permitido, tampoco por el proveedor de respaldo ni hacia un servidor propio en internet.
- El registro ya no guarda el texto de preguntas, respuestas ni lo que oye el micrófono. Para revisarlo tras una partida, pon `memory.log_conversations: true` en la configuración o arranca con `-v`.
- Las fichas de la wiki se buscan al momento solo con los perfiles incluidos; para un perfil añadido por ti, `knowledge.wiki_lookup: all`.
- La descarga de conocimiento comprueba la dirección a la que se conecta de verdad y el `robots.txt` del sitio al que redirige una página.
- El navegador se abre con un enlace de un solo uso en vez de con el token, y la API rechaza lo que llega sin token antes de leerlo.
- Un error al guardar una clave ya no la muestra en pantalla.
- Las expresiones regulares de un perfil no pueden dejar colgado el programa; un guardado dañado deja de releerse sin fin.
- pypdf 7.4.2 y Vite 8.4.6, con sus arreglos de seguridad.
- La descarga de conocimiento se conecta a la dirección que ha comprobado: un nombre que cambia de dirección a media descarga ya no la lleva a tu equipo ni a tu red.
- La clave de tu servidor de modelos solo se envía al servidor para el que la guardaste. Si cambias la dirección, hay que escribirla otra vez.
- En Linux, otro usuario del equipo no puede usar el enlace con el que se abre el navegador ni pedir que se abra.
- La wiki de Stardew Valley vuelve a responder: la descarga de conocimiento y las fichas al momento van por HTTP/2, que es lo único que acepta. Si un sitio exige una comprobación de navegador, se dice tal cual en vez de un «error 403».
- Las voces de Piper y los modelos de Whisper se descargan de una revisión fija; las voces recomendadas, además, con su hash.
- Los datos de Stardew Valley que vienen de su wiki llevan su licencia (CC BY-NC-SA 3.0) y su atribución.

### Para jugar

- Una pregunta que acaba después del plazo de escucha ya no se pierde.
- Cambiar un ajuste a media respuesta ya no la corta, y mover el volumen o el overlay no reinicia la voz.
- La GUI guarda solo lo que cambias: ya no deshace lo que game-pal detecta solo (juego, modelo, visión) ni la confianza en un plugin.
- Si la voz no puede arrancar (sin micrófono, sin red), los atajos del chat y de silenciar siguen funcionando.
- Al cambiar de juego no se arrastra la pantalla ni la conversación del anterior.
- Leer la pantalla en 4K o Retina ya no frena la voz ni las respuestas.
- Una descarga de wiki interrumpida al cerrar se retoma sola.
- Una base de datos dañada (un apagón, un disco lleno) ya no impide arrancar: se aparta y se empieza con una nueva.
- En Linux, game-pal ya no lee sus propias respuestas del overlay.
- En Windows, la voz del sistema pronuncia bien tildes y eñes, habla en el idioma de las respuestas y no abre una ventana en cada frase.
- Con la interfaz en inglés, lo que falta para empezar, la prueba de conexión, los errores y los avisos de estado salen en inglés; la línea de comandos sigue el idioma del sistema.
- El coste se calcula también para modelos con fecha en el nombre.
- Dos ajustes nuevos en la GUI: guardar el texto de las conversaciones en el registro (Memoria) y buscar fichas en la wiki de un perfil añadido por ti (Conocimiento).
- En la GUI: atajos con Esc y flechas, aviso de sesión caducada, «Probar voz» dice por qué no suena, y el asistente no cambia a la nube solo por mirar su pestaña.

## 0.1.1

### Para jugar

- La frase clave ya no se activa con frases parecidas: «Hey man» no vale por «hey pal», ni «Tu compañero de clase» o «Mi compañero está aquí» por «oye compañero».
- Con push-to-talk se pueden grabar hasta 60 s: antes, pasados 15 s, solo se transcribía lo dicho a partir de ahí. Si la tecla se queda pulsada, al llegar al límite se pregunta lo grabado.
- Una pregunta nunca se queda sin cerrar: si algo falla antes de empezar a responder, se muestra el error en vez de quedarse esperando.
- El asistente de inicio ya no cambia la dirección del servidor que has escrito a mano por la detectada.
- Conversación seguida: tras responder, sigue escuchando unos segundos sin frase clave (más si acaba preguntando), y lo que digas lleva la conversación anterior. Se ajusta en Voz › «follow_up_seconds».
- Al reconocer el juego lo dice sobre él («He reconocido Stardew Valley. Para preguntarme, di «oye compañero»…»).
- «Oye compañero» con una pausa en medio ya no se pierde, y lo que casi era la frase clave queda en el registro.
- El modelo se precalienta también para la visión y lo reintenta si falla; la captura va solo con preguntas sobre lo que se ve.
- Mira la pantalla al responder: si el modelo ve imágenes (como Qwen 3.6 en NVIDIA PAIR), se activa solo y las preguntas sobre lo que se ve («¿qué hago aquí?», «¿qué árboles son esos?») van con una captura.
- Responde a lo que se pregunta: el estado de la partida guardada es contexto, no algo que resumir en cada respuesta.
- Encuentra las fichas de la wiki aunque Whisper escriba el nombre casi bien («árbules frutales», «minicaja de música»).
- El modelo se precalienta al arrancar: la primera respuesta ya no tarda 8 s en empezar.
- «Para», «parar», «calla» o «basta» lo callan también mientras habla, aunque el micrófono oiga a la vez su voz.
- Más paciencia al escuchar la pregunta (1,1 s de silencio), y una pregunta que se queda a medias («¿podemos con…») espera al resto. Una palabra suelta («Nada.») ya no se toma como pregunta.
- Mientras te escucha o te habla, la lectura de pantalla espera, y el OCR usa 2 hilos en vez de todos: la voz y la transcripción ya no se quedan sin CPU.
- La frase clave se reconoce al vuelo, en la primera pausa, sin esperar a que acabes de hablar: el aviso de «te escucho» llega enseguida y la pregunta puede ir en la misma frase.
- Whisper ya no reintenta cuando duda (una frase de 2 s llegaba a tardar 9 s) y, para la frase clave, solo transcribe el principio de lo dicho.
- «Para» y «gracias» solo callan a game-pal si es todo lo que dices: su propia voz, oída por el micrófono, cortaba las respuestas a media frase y apagaba el overlay.
- La voz suena seguida: un solo flujo de audio para toda la respuesta, con más margen, en vez de uno por frase.
- La tarjeta del overlay no se va mientras game-pal sigue hablando.
- Las fichas de la wiki se buscan en paralelo y, si tardan más de 3,5 s, se responde sin ellas (antes se esperaba hasta 8 s).
- El registro guarda cada pregunta, cuánto tardó cada parte y la respuesta, para poder revisar una partida; ya no se llena con las descargas.
- macOS ya no avisa de clases de FFmpeg duplicadas: Whisper no carga PyAV, que no necesita.
- Chat encima del juego: Ctrl+Alt+C (o el botón de Inicio) abre el historial de preguntas y avisos con un campo para escribir, sin salir de la partida. Intro envía, Esc cierra y el teclado vuelve al juego.

### Modelos

- El servidor de modelos puede estar en otro equipo de tu red (http con su IP o nombre `.local`) o en internet por https, con clave opcional si la pide.
- «Probar conexión» en Modelos, en cada nube y en el asistente: dirección, conexión, servidor, modelo y una respuesta real, con qué hacer si algo falla. El error del servidor se muestra tal cual.
- El asistente deja escribir la dirección del servidor aunque no detecte ninguno, y no obliga a descargar nada.

### Instalar

- En macOS, game-pal pide al arrancar los permisos que necesita (Grabación de pantalla, Monitorización de entrada para los atajos y, con la voz, el micrófono). Los atajos se activan solos en cuanto se concede el permiso del teclado.
- En Windows avisa si el micrófono está bloqueado y abre su panel.

### Por dentro

- Dependencias al día con los arreglos de seguridad publicados (pillow, pypdf, certifi, filelock, lxml-html-clean, opentelemetry-api) y PyAV 19.0.2, que corrige una corrupción de memoria al decodificar audio.

## 0.1.0

Primera versión utilizable.

### Para jugar

- Mira la ventana del juego, lee su texto y reconoce pantallas declaradas en perfiles, sin coordenadas.
- Perfiles incluidos: Hades II (con lector del guardado), Stardew Valley (con lector del guardado) y genérico.
- Preguntas por texto, por voz con frase clave o pulsando una tecla o un botón del mando.
- Respuestas en un overlay sobre el juego, por texto o habladas, y avisos por su cuenta en los momentos clave.
- Conocimiento desde wikis y documentos, con fuentes citadas.
- Memoria opcional entre sesiones, exportable y borrable.

### Modelos

- Motor local gestionado: llama.cpp en la variante del equipo, con Gemma 4 y Qwen 3.5 verificados por SHA-256.
- Niveles de hardware del 0 al 3, propuestos según la memoria y la gráfica.
- Servidor propio compatible con OpenAI (Ollama, LM Studio…), y OpenAI, Claude y OpenRouter opcionales por tarea, con respaldo y panel de actividad.
- Si usas tu propio servidor, game-pal lo encuentra solo y elige un modelo que quepa en tu equipo.
- Los errores de los modelos se explican con qué hacer (servidor cerrado, modelo sin descargar, puerto ocupado, clave no válida…).

### Instalar

- Asistente de primer uso en cuatro pasos: juego, modelo de IA (motor de game-pal según el equipo, servidor propio o nube, con prueba), comprobación de que todo funciona y voz.
- Desde el código basta `uv run game-pal`: compila la GUI solo. `game-pal doctor` revisa el equipo y explica cómo arreglar lo que falte; docs/problemas.md recoge los problemas frecuentes.
- Detecta el juego abierto y cambia a su perfil; los idiomas se toman del sistema la primera vez.
- GUI más sencilla: menú agrupado, guardado automático, opciones avanzadas plegadas, «Lo que falta» en Inicio y barra de progreso en las descargas.
- Instaladores para Windows x64 y ARM64, macOS Apple Silicon y Linux x64, con icono en la bandeja.
- Atestación de procedencia (Sigstore) y sumas SHA-256 en cada versión.

### Para crear perfiles

- `game-pal new-profile` crea el esqueleto de un perfil válido.
- Guía completa en docs/profiles.md: señales, vocabulario, avisos, prompts, fuentes, lectores de guardado y cómo compartirlo.
