# Tablero de variables · Consumo masivo

Página de una pantalla con variables económicas (precios, consumo, dólar, tasas, granos, futuros de dólar A3).

- `index.html`: el tablero. Lee `datos.json` al abrir y cada 10 minutos.
- `actualizar.py`: trae los datos de las fuentes públicas y reescribe `datos.json`. Si una fuente falla, deja el valor anterior.
- `.github/workflows/actualizar.yml`: corre el actualizador de lunes a viernes cada 30 minutos de 10 a 18 hs (Argentina) y una corrida completa a las 20:30. También se puede correr a mano desde la pestaña **Actions → Actualizar datos del tablero → Run workflow**.

Las variables sin fuente automática (IPC Córdoba, IPC CABA, CAME, Scentia, FAECYS, EPEC, etc.) se cargan a mano en el bloque `DATA` de `index.html`.
