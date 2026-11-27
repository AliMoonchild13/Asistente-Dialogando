# Asistente de Movilidad Internacional

Oficina Dialogando con el Mundo – Universidad de Cundinamarca.  
Sistema de información con base de datos PostgreSQL, Power BI y un agente de IA con RAG para consultar las cifras de movilidad y los informes finales de los participantes.

## Versión v3.3: Orquestación con n8n para Power BI

- Orquestador n8n (compose.n8n.yml y n8n/): cada hora sube a una carpeta de SharePoint, por
  medio de Microsoft Graph, el archivo que lee Power BI, reemplazando el anterior. Pasos en
  n8n/LEEME_n8n.txt.
- El archivo para Power BI ahora se llama `BD-MOVILIDAD POWER BI.xlsx` (antes `movilidad_powerbi.xlsx`).

Versiones anteriores: v3.2 agregó la página de carga (carga/) y la medición de tiempos
(medir_tiempos.py); v3.1, el servidor Ubuntu con Nginx y HTTPS.

## Datos y claves

Este repositorio **no** contiene datos personales (Excel, informes, respaldos) ni claves.
La configuración se copia de `.env.example` a `.env`, que está excluido de Git.
