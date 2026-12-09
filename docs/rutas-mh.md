# Rutas de MH Outlanders (experimental)

Esta pestaña (**MH Outlanders → Navegación**) es exclusiva de Monster Hunter Outlanders. Sirve para mover el juego entre pantallas con rutas, como en Express o Laravel. Más adelante los sets las van a usar para llegar a la pantalla del aventurero.

## Ideas

| Web | Aquí |
|---|---|
| Ruta `/menu/aventureros` | Una pantalla del juego. `/` es la aldea o el mundo. |
| Controlador | La **salida**: un tap (o la tecla Atrás) que lleva de una pantalla a otra. |
| `redirect()->back()` | La salida de **regreso** que se crea con cada ruta (por defecto, la tecla Atrás). |
| Middleware | El **testigo**: una zona de la pantalla (un icono o la ruta escrita arriba a la izquierda) que confirma que llegaste. |

No importa el camino por el que llegaste. Primero se reconoce la pantalla actual con los testigos, luego se busca el camino de salidas más corto y se recorre. Si te mueves a mano, la siguiente vez se ubica solo. Si no reconoce la pantalla, presiona Atrás hasta 3 veces.

Una ruta sin testigo se recorre **a ciegas**: toca, espera un momento fijo y supone que llegó.

## Uso

1. Abre el juego (**Iniciar juego**) y luego **Abrir overlay de rutas**. El control se pausa mientras el overlay está abierto.
2. Aparecen dos cosas:
   - **Encima del juego:** un lienzo con borde punteado.
   - **Al lado:** el panel, con el navbar de rutas.
3. **Ctrl+clic** manda un tap al juego y **Ctrl+arrastrar** desliza. Así te mueves por el juego sin cerrar el overlay.
4. **Modo edición** (botón **✎ Editar** o la tecla **E**): solo ahí se ven y se mueven los puntos y los testigos, y aparecen las salidas y el testigo de la ruta elegida. Fuera de edición, un clic suelto no cambia nada. El depurador y el log están en kb2pad, en la pestaña **MH Outlanders**; sobre el juego solo queda una línea de estado.
5. **Crear `/menu`** (en modo edición):
   1. Selecciona `/` y presiona **+ Ruta** → `menu`.
   2. Con el juego en la aldea, arrastra (o haz clic) el **punto verde** sobre el botón del menú.
   3. Prueba con **▶ Probar**.
   4. En **Salidas de /menu**, el regreso viene con *Atrás de Android*. Si el juego no responde a esa tecla, cámbialo a *Tap* y coloca el punto en la X.
6. **Testigo:** con el juego en esa pantalla, presiona **Dibujar** y arrastra un rectángulo sobre algo que solo esa pantalla tenga.
   - Si la pantalla tiene la ruta escrita arriba a la izquierda (`Aventurero/Equipamiento`), usa esa franja.
   - Puedes sumar hasta 4 muestras con **+ Muestra**. Con fondos distintos reconoce mejor.
   - Arriba del panel, **Aquí:** muestra la pantalla que reconoce en vivo y su puntaje.
7. **Rutas anidadas:** selecciona `/menu` → **+ Ruta** → `aventureros` y te queda `/menu/aventureros`.
8. **+ Salida** sirve para conectar pantallas que no son padre e hija. Por ejemplo `/brigada/multijugador` → `/`, con el botón que te regresa al mundo.

## Grupos (pantallas que abren en su última pestaña)

Al tocar *Aventureros*, el juego abre la última pestaña que usaste: Atributo, Equipamiento… Por eso `/menu/aventureros` no es una pantalla, sino un **grupo**, como `Route::group`.

1. Selecciona `/menu/aventureros` y, en modo edición, marca **Grupo**. Su testigo se quita, porque el grupo no tiene pantalla propia.
2. Crea una hija por pestaña: `atributos`, `equipo`… Cada una tiene su testigo, que es la ruta escrita arriba a la izquierda. Su punto es el **icono de su pestaña** en la columna derecha.
3. Las salidas del grupo (las pestañas y el regreso al menú) se pueden usar desde **cualquier** hija. En la lista aparecen como "(del grupo)".

Al pedir `/menu/aventureros/equipo`, toca Aventureros, mira en qué pestaña cayó y, si no es Equipo, toca la pestaña. Al pedir solo `/menu/aventureros`, le basta con caer en cualquier pestaña.

### Pantalla aparte (dentro de un grupo)

Algunas rutas se abren desde cualquier pestaña del grupo, pero llevan a otra pantalla que **ya no tiene las pestañas**. Es el caso del libro de **reflexiones**. Para esas, marca **Pantalla aparte** en modo edición:

- **Entrada:** el tap del libro, que vale desde cualquier pestaña.
- **Salidas:** no usa las salidas del grupo.
- **Regreso:** la flecha ←, que vuelve al grupo, a la pestaña de donde saliste.
- **Testigo:** pon algo fijo de esa pantalla, como "Reflexiones obtenidas". Arriba dice el arma ("Aventurero/Espadas dobles") y eso cambia con el arma.

En el navbar se marca con ↗.

## Depurador

Selecciona la ruta destino en el navbar y usa estas teclas:

- **F8 ▶ Ir / Continuar:** corre hasta llegar o hasta un breakpoint. Doble clic en el navbar hace lo mismo.
- **F10 ⤼ Paso:** ejecuta una salida (un segmento) y se detiene.
- **F11 ⤓ Fase:** recorre las fases de cada salida:
  - *antes:* el middleware del origen.
  - *controlador:* muestra con un círculo rojo dónde va a tocar.
  - *espera*
  - *después:* ¿llegó?
- **Shift+F5:** detener.
- **● Break:** marca una ruta. Al correr, se detiene al llegar ahí.

Antes de cada tap hay una **pausa** (0.6 s por defecto, ajustable en cada salida). Sirve para que la pantalla termine su animación, porque el juego ignora los taps a media animación. Al llegar, el testigo tiene que mantenerse un momento para darlo por bueno. Si después del tap sigues en la pantalla de origen, **repite el tap una vez**.

Si una salida falla (no llegó o no reconoce la pantalla), **se pausa en ese punto** en lugar de abortar. Puedes mover el punto, volver a capturar el testigo o moverte con Ctrl+clic. Luego sigue con F8 y vuelve a ubicarse.

## Detalles

- Las rutas se guardan en `mh_outlanders_rutas.json`, dentro de la carpeta de config. Se pueden exportar e importar desde la pestaña.
- **Captura:**
  - Se lee la ventana de scrcpy, igual que el reconocimiento de iconos. En Linux necesita X11/XWayland ("Forzar X11").
  - En Windows el overlay se oculta de la captura.
  - Si la ventana no se puede leer, usa `adb screencap`, que es más lento.
- **Taps:** salen por un scrcpy-server propio.
  - Los de las rutas llevan un poco de ruido.
  - Los de Ctrl+clic y ▶ Probar van exactos.

## Sets (primera versión: arma + armaduras)

Guarda y vuelve a poner el arma y las 5 armaduras del aventurero que esté seleccionado. No usa OCR: el nombre de cada pieza (el título del panel derecho) se compara como imagen, igual que los testigos.

1. **Rutas:** necesitas una ruta a cada pantalla de pieza (`…/equipo/arma`, `/yelmo`, `/cota`…). En **MH Outlanders → Sets** elige qué ruta es cada pieza; se adivinan por el nombre.
2. **Calibrar una vez:** en el overlay, con modo edición y el juego en cualquier pantalla de pieza, abre el grupo **"Pantalla de pieza"** y marca:
   - **Título:** el nombre de la pieza en el panel derecho.
   - **'Equipado en…':** la línea que sale cuando la pieza está puesta.
   - **Cuadrícula:** las 3×3 celdas visibles de "En posesión actualmente".
   - **Botón Equipar:** abajo a la derecha.

   Se dibuja en morado.
3. **Guardar set actual…** (pestaña, con el set puesto): captura la pantalla de equipamiento completa (la vista previa del set en la pestaña; más adelante, de ahí se puede leer con OCR), visita las 6 pantallas y guarda el título, la línea "Equipado en" y la miniatura de la celda seleccionada (la del borde amarillo, que es la equipada).
4. **Aplicar:** en cada pieza, si el título ya coincide, la deja. Si no:
   1. Escanea **toda la cuadrícula sin tocar**. Desliza la miniatura de arriba a abajo por cada columna (tras un scroll las filas quedan a medias y arriba están "Recomendado" y el letrero "En posesión actualmente"). Compara color y bordes, ignorando las esquinas de cada celda: retrato de quien la trae puesta, pulgar, rareza y elemento.
   2. Solo toca la celda parecida y confirma con el título.
   3. Toca Equipar y confirma con "Equipado en".
   4. Si no hay ninguna parecida en lo visible, hace scroll lento.

   Al final te da un resumen por pieza.
5. **Detener** corta en cualquier momento.
5b. **Iconos de Equipamiento (opcional, recomendado).** En el overlay → Editar, con el juego en Aventurero/Equipamiento, marca *Icono del arma* (solo el dibujo) e *Iconos de armadura* (del borde de arriba del icono del yelmo al borde de abajo del de las grebas, solo el ancho del icono). Al guardar se toman los 6 iconos de esa pantalla y, en cada pantalla de pieza, se mide solo qué tamaño tiene el icono en la cuadrícula (sale en el log, p. ej. 0.68). Al aplicar se busca con el icono **y** con la miniatura, y al final vuelve a Equipamiento y compara los 6 iconos: `verificacion en Equipamiento: 6/6`.
5c. **Guardar sin salir del juego: Alt + U** (se cambia en *Sticks y teclas especiales*). Sale una ventanita encima del juego con el nombre (sugiere el set seleccionado en la pestaña); Enter guarda, Esc cancela. Mientras escribes, el control está en pausa. Al terminar avisa en la bandeja.
5d. **Aplicar sin salir del juego: Alt + A.** Ventanita con tus sets (cada uno con sus 6 iconos): escribe para filtrar, ↑ ↓ para elegir, Enter aplica, Esc cancela. Avisa en la bandeja al terminar (Verificado 6/6).
6. Al seleccionar un set en la lista se ve **cómo se guardó**: la pantalla de equipamiento de ese momento y, abajo, la miniatura y el nombre de cada pieza tal como se van a buscar.

Limitaciones:
- **Piezas mejoradas:** si mejoraste una pieza (IV → V), el título cambia y ya no coincide. Vuelve a guardar el set.
- **Avisos encima del panel:** cosas como una solicitud de amistad hacen fallar esa pieza.
