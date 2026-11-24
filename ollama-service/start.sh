#!/bin/sh
# Arranca Ollama y descarga el modelo si no está en el volumen.
# Modelo: qwen2.5-coder:1.5b — el más chico de la lista de prioridades del
# backend (select_optimal_model lo elige si está instalado). En CPU de
# Railway un modelo más grande tardaría demasiado y pediría más RAM.
set -e

MODEL="qwen2.5-coder:1.5b"

ollama serve &
SERVER_PID=$!

# Esperar a que el servidor responda (ollama list habla con el servidor).
until ollama list >/dev/null 2>&1; do
  sleep 2
done

# Descargar el modelo solo si no está ya en el volumen persistente.
if ! ollama list | grep -q "$MODEL"; then
  echo "Descargando modelo $MODEL ..."
  ollama pull "$MODEL"
fi

echo "Ollama listo con $MODEL"
wait $SERVER_PID
