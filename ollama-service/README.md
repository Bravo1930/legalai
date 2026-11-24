# Ollama como servicio aparte en Railway (LegalAI México)

## Para qué
El backend de LegalAI busca Ollama en `OLLAMA_BASE_URL`. En Railway no hay
Ollama, por eso el análisis con IA fallaba ("Fallo de inferencia en Ollama
tras 3 intentos"). Este servicio corre Ollama dentro del mismo proyecto de
Railway, así el backend lo alcanza por la red privada, sin dominio y sin
que la laptop de Armando tenga que estar prendida.

## Cómo se crea en Railway (dashboard)
1. En el proyecto de LegalAI, **New Service → GitHub Repo → Bravo1930/legalai**.
2. En ese servicio, **Settings → Root Directory: `ollama-service`** y
   **NO** le pongas dominio público (debe ser solo red privada).
3. **Variables → Add Volume**, montado en `/root/.ollama` (ahí viven los
   modelos; sin volumen se vuelven a descargar en cada despliegue).
4. Esperar a que el despliegue esté verde (la primera vez tarda varios
   minutos porque descarga el modelo qwen2.5-coder:1.5b, ~1 GB).
5. En el servicio del **backend** (y en el worker si existe como servicio
   aparte), poner la variable:
   `OLLAMA_BASE_URL=http://ollama.railway.internal:11434`
   `OLLAMA_ALLOW_PUBLIC_IPS` se queda en `false`: el host
   `ollama.railway.internal` termina en `.internal`, que el código ya
   acepta como red privada.
6. Verificar: en el backend, `GET /api/tags` vía Ollama debe listar
   `qwen2.5-coder:1.5b`; luego probar "Ejecutar Análisis Jurídico" en el
   tablero de LegalAI.

## Costo estimado
Railway cobra por uso (vCPU + RAM). Ollama con el modelo 1.5b necesita
~2 GB de RAM; prendido 24/7 suma del orden de **$10–20 USD/mes** extra
sobre lo que ya paga el proyecto. Si se dispara, el servicio se puede
pausar desde el dashboard.

## Por qué el modelo chico
Railway no tiene GPU: la inferencia es por CPU. El backend tiene un
timeout de 120 s por análisis; el modelo 1.5b es el que cabe en ese tiempo
con la RAM disponible. La calidad es menor que qwen2.5:7b en la laptop,
pero es funcional para el análisis jurídico básico.
