# Sets de MH Outlanders (experimental)

Pestaña **Sets MH (experimental)**. Solo sirve para Monster Hunter Outlanders. Por ahora hace el primer paso del gestor de sets: llegar sola a la pantalla del Aventurero, desde donde estés.

## Cómo funciona

No repite coordenadas a ciegas. En cada paso hace esto:

1. **Captura** la pantalla con `adb exec-out screencap`, sin depender de la ventana de scrcpy.
2. **Reconoce** en qué pantalla estás usando su *testigo*:
   - Campo: el botón de cuadritos de arriba a la derecha.
   - Menú: el botón Aventureros.
   - Las demás: la ruta de arriba a la izquierda (`Aventurero/Equipamiento/Arma`...). Esa se compara con un filtro de bordes para que el fondo 3D no estorbe.
3. **Decide** qué hacer:
   - Si hay camino al destino, toca el siguiente punto.
   - Si no reconoce la pantalla, presiona Atrás, con un límite de 4 veces. En el campo nunca presiona Atrás.
4. **Espera** a que la pantalla cambie y vuelve a mirar.

Los toques salen de un scrcpy-server propio. Cada uno cae en un punto al azar cerca del punto configurado, y las pausas entre pasos son variables.

## Primer uso

1. En el paso 1, selecciona una pantalla en la tabla. Abre esa pantalla en el juego y presiona **Capturar como esta pantalla**. Repite con todas las pantallas. Mínimo hacen falta Campo, Menú y Aventurero/Atributo.
   - Puedes guardar hasta 4 muestras por pantalla. Si son con fondos distintos (el personaje volteado o otra zona de la aldea), reconoce mejor.
   - El cuadro verde de la vista previa marca la zona que se usó para reconocerla.
2. Usa **¿Dónde estoy?** en varias pantallas. El puntaje del reconocido debería salir arriba de 0.80 (o de 0.70 en las pantallas con ruta) y el segundo lugar muy abajo.
3. En el paso 3, revisa los puntos con **Tocar este punto**. Si alguno no cae donde debe, corrígelo con **Elegir en captura...**.
4. Prueba **Probar Atrás**. Si la tecla Atrás de Android no hace nada en el juego, cambia a *Toque en pantalla* y ajusta el punto `atras`.
5. En el paso 2, primero corre **Ir** con *Solo simular* activado. Así solo dice qué haría. Cuando cuadre, quita la casilla.

Los datos se guardan en `mh_outlanders.json`, en la carpeta de config de kb2pad.

## Siguientes pasos

- Elegir aventurero por su retrato en la columna izquierda.
- Guardar el set desde `Aventurero/Equipamiento`: nombres, rareza y miniaturas.
- Buscar cada pieza en el inventario con scroll y confirmar con el panel ("Equipado en ...").
