# Ollama en Railway — servicio aparte para LegalAI México
FROM ollama/ollama:latest

# El servidor debe escuchar en 0.0.0.0 para que el backend lo alcance
# por la red privada de Railway (ollama.railway.internal:11434).
ENV OLLAMA_HOST=0.0.0.0:11434

COPY start.sh /start.sh
RUN chmod +x /start.sh

EXPOSE 11434

ENTRYPOINT ["/start.sh"]
