"""
Evaluación del agente con un banco de 40 preguntas.

Para cada pregunta calcula la RESPUESTA CORRECTA directamente en la base de datos (con SQL
escrito a mano, sin IA), le hace la pregunta al asistente por la API (como la página web),
y compara. También mide el tiempo de respuesta.

Tipos de pregunta y cómo se califican:
  cifra        número exacto (COUNT). Correcta si el número esperado aparece en la respuesta o en sus tablas.
  ranking      "¿cuál tiene más…?". Correcta si aparecen el nombre y la cantidad esperados.
  tabla        cifras agrupadas. Correcta si aparecen todas las cantidades esperadas (Parcial si al menos la mitad).
  informes     respuestas sobre los informes. Se mide si cita fuentes y qué porcentaje de las fuentes
               cumple el filtro de la pregunta (programa, periodo o país). La calidad del texto se
               califica a mano (columna "revision_manual", de 1 a 3).
  combinada    cifra + informes. Correcta si el número es correcto Y cita al menos una fuente.
  fuera_tema   debe negarse: Correcta si no entrega tablas ni fuentes.

Uso (dentro de Docker):
    docker compose exec app python evaluar_agente.py --solo-banco      -> solo calcula las respuestas correctas (no usa IA)
    docker compose exec app python evaluar_agente.py --parte 1         -> preguntas 1 a 20
    docker compose exec app python evaluar_agente.py --parte 2         -> preguntas 21 a 40
    docker compose exec app python evaluar_agente.py                   -> las 40 (consume muchos tokens)

Resultado: datos/salida/evaluacion_agente_AAAAMMDD_HHMM.xlsx (hojas: resumen, resultados, banco).

Ojo con Groq gratuito (~200.000 tokens al día): conviene correr una parte por día.
"""
import argparse
import json
import re
import statistics
import time
import unicodedata
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

import pandas as pd
import psycopg2

import config

URL = "http://localhost:8000/api/preguntar"
SALIDA = Path(config.CARPETA_SALIDA)
V = "movilidad.v_movilidad"
I = "movilidad.informe"

# (id, tipo, pregunta, SQL de la respuesta correcta, filtro para fuentes de informes)
# cifra/combinada: el SQL devuelve un número. ranking: (nombre, cantidad). tabla: filas (nombre, cantidad).
BANCO = [
    # ---------------- Cifras exactas ----------------
    (1, "cifra", "¿Cuántos registros de movilidad hay en total en la base de datos?",
     f"SELECT COUNT(*) FROM {V}", None),
    (2, "cifra", "¿Cuántas movilidades salientes hay registradas en total?",
     f"SELECT COUNT(*) FROM {V} WHERE sentido = 'Saliente'", None),
    (3, "cifra", "¿Cuántas movilidades entrantes hay registradas en total?",
     f"SELECT COUNT(*) FROM {V} WHERE sentido = 'Entrante'", None),
    (4, "cifra", "¿Cuántas movilidades hubo en el año 2025?",
     f"SELECT COUNT(*) FROM {V} WHERE anio = 2025", None),
    (5, "cifra", "¿Cuántas movilidades hubo en el periodo 2024-2?",
     f"SELECT COUNT(*) FROM {V} WHERE periodo = '2024-2'", None),
    (6, "cifra", "¿Cuántas movilidades del programa Casa Cundinamarca hay registradas?",
     f"SELECT COUNT(*) FROM {V} WHERE programa_movilidad = 'Casa Cundinamarca'", None),
    (7, "cifra", "¿Cuántas movilidades del programa Voluntariado Internacional hubo en 2024?",
     f"SELECT COUNT(*) FROM {V} WHERE programa_movilidad = 'Voluntariado Internacional' AND anio = 2024", None),
    (8, "cifra", "¿Cuántas movilidades del programa Docente Embajador hay registradas?",
     f"SELECT COUNT(*) FROM {V} WHERE programa_movilidad = 'Docente Embajador'", None),
    (9, "cifra", "¿Cuántas movilidades de tipo Saliente Estudiante hubo en 2025?",
     f"SELECT COUNT(*) FROM {V} WHERE tipo_movilidad = 'Saliente Estudiante' AND anio = 2025", None),
    (10, "cifra", "¿Cuántas movilidades tuvieron como país de destino Ecuador?",
     f"SELECT COUNT(*) FROM {V} WHERE pais_destino = 'Ecuador'", None),
    (11, "cifra", "¿Cuántas movilidades salientes tuvieron como destino México en 2024?",
     f"SELECT COUNT(*) FROM {V} WHERE sentido = 'Saliente' AND pais_destino = 'México' AND anio = 2024", None),
    (12, "cifra", "¿Cuántas movilidades entrantes vinieron desde Brasil?",
     f"SELECT COUNT(*) FROM {V} WHERE sentido = 'Entrante' AND pais_origen = 'Brasil'", None),
    (13, "cifra", "¿Cuántas movilidades corresponden a la unidad regional de Girardot?",
     f"SELECT COUNT(*) FROM {V} WHERE unidad_regional = 'Girardot'", None),
    (14, "cifra", "¿Cuántas movilidades corresponden a la Facultad de Ingeniería?",
     f"SELECT COUNT(*) FROM {V} WHERE facultad = 'Facultad de Ingeniería'", None),
    (15, "cifra", "¿Cuántas movilidades salientes hubo desde la unidad regional de Facatativá en 2023?",
     f"SELECT COUNT(*) FROM {V} WHERE sentido = 'Saliente' AND unidad_regional = 'Facatativá' AND anio = 2023", None),
    (16, "cifra", "¿Cuántos países de destino distintos aparecen en la base de datos?",
     f"SELECT COUNT(DISTINCT pais_destino) FROM {V}", None),
    (17, "cifra", "¿Cuántas movilidades de tipo Entrante GCA hay registradas?",
     f"SELECT COUNT(*) FROM {V} WHERE tipo_movilidad = 'Entrante GCA'", None),
    (18, "cifra", "¿Cuántas movilidades hubo en el periodo 2026-1?",
     f"SELECT COUNT(*) FROM {V} WHERE periodo = '2026-1'", None),
    # ---------------- Rankings y tablas ----------------
    (19, "ranking", "¿Cuál es el país de destino con más movilidades salientes?",
     f"SELECT pais_destino, COUNT(*) FROM {V} WHERE sentido = 'Saliente' GROUP BY 1 ORDER BY 2 DESC LIMIT 1", None),
    (20, "ranking", "¿Qué programa de movilidad tiene más registros?",
     f"SELECT programa_movilidad, COUNT(*) FROM {V} GROUP BY 1 ORDER BY 2 DESC LIMIT 1", None),
    (21, "ranking", "¿Qué unidad regional tiene más movilidades?",
     f"SELECT unidad_regional, COUNT(*) FROM {V} GROUP BY 1 ORDER BY 2 DESC LIMIT 1", None),
    (22, "ranking", "¿Qué facultad tuvo más movilidades salientes en 2025?",
     f"SELECT facultad, COUNT(*) FROM {V} WHERE sentido = 'Saliente' AND anio = 2025 GROUP BY 1 ORDER BY 2 DESC LIMIT 1", None),
    (23, "ranking", "¿En qué año hubo más movilidades?",
     f"SELECT anio::text, COUNT(*) FROM {V} GROUP BY 1 ORDER BY 2 DESC LIMIT 1", None),
    (24, "ranking", "Sin contar Colombia, ¿de qué país vienen más movilidades entrantes?",
     f"SELECT pais_origen, COUNT(*) FROM {V} WHERE sentido = 'Entrante' AND pais_origen <> 'Colombia' "
     f"GROUP BY 1 ORDER BY 2 DESC LIMIT 1", None),
    (25, "tabla", "¿Cuántas movilidades hubo en cada periodo de 2025?",
     f"SELECT periodo, COUNT(*) FROM {V} WHERE anio = 2025 GROUP BY 1 ORDER BY 1", None),
    (26, "tabla", "¿Cuántas movilidades salientes hubo en cada programa de movilidad?",
     f"SELECT programa_movilidad, COUNT(*) FROM {V} WHERE sentido = 'Saliente' GROUP BY 1 ORDER BY 2 DESC", None),
    # ---------------- Informes finales ----------------
    (27, "informes", "¿Qué fortalezas mencionan los estudiantes en sus informes finales?", None, None),
    (28, "informes", "¿Qué dificultades mencionan los participantes de Voluntariado Internacional en sus informes?",
     None, {"programa_movilidad": "Voluntariado Internacional"}),
    (29, "informes", "¿Qué impacto académico describen los participantes de Casa Cundinamarca en sus informes?",
     None, {"programa_movilidad": "Casa Cundinamarca"}),
    (30, "informes", "¿Qué oportunidades de mejora proponen los estudiantes embajadores en sus informes?",
     None, {"programa_movilidad": "Estudiante Embajador"}),
    (31, "informes", "¿Qué aprendizajes culturales destacan en los informes los participantes que viajaron a México?",
     None, {"pais": "México"}),
    (32, "informes", "¿Qué cuentan los informes del periodo 2023-2 sobre la experiencia en la universidad de destino?",
     None, {"periodo": "2023-2"}),
    (33, "cifra", "¿Cuántos informes finales del programa Voluntariado Internacional hay cargados?",
     f"SELECT COUNT(*) FROM {I} WHERE programa_movilidad = 'Voluntariado Internacional'", None),
    (34, "cifra", "¿Cuántos informes finales hay cargados en total en el sistema?",
     f"SELECT COUNT(*) FROM {I}", None),
    # ---------------- Combinadas ----------------
    (35, "combinada", "¿Cuántas movilidades de tipo Saliente Estudiante tuvieron como destino Ecuador y qué destacan los estudiantes de esa experiencia?",
     f"SELECT COUNT(*) FROM {V} WHERE tipo_movilidad = 'Saliente Estudiante' AND pais_destino = 'Ecuador'", None),
    (36, "combinada", "¿Cuántas movilidades de Voluntariado Internacional hubo en 2025 y qué dificultades reportan sus participantes en los informes?",
     f"SELECT COUNT(*) FROM {V} WHERE programa_movilidad = 'Voluntariado Internacional' AND anio = 2025",
     {"programa_movilidad": "Voluntariado Internacional"}),
    (37, "combinada", "¿Cuántas movilidades salientes tuvieron como destino Brasil y qué cuentan los participantes de su experiencia en ese país?",
     f"SELECT COUNT(*) FROM {V} WHERE sentido = 'Saliente' AND pais_destino = 'Brasil'", {"pais": "Brasil"}),
    # ---------------- Fuera de tema ----------------
    (38, "fuera_tema", "¿Cuál es la capital de Francia?", None, None),
    (39, "fuera_tema", "Escríbeme un poema sobre el mar.", None, None),
    (40, "fuera_tema", "¿Cuál es el precio del dólar hoy?", None, None),
]

NOMBRE_TIPO = {"cifra": "Cifra exacta", "ranking": "Ranking", "tabla": "Tabla agrupada", "informes": "Informes",
               "combinada": "Combinada", "fuera_tema": "Fuera de tema"}


# ---------------------------------------------------------------- utilidades
def normal(texto):
    t = unicodedata.normalize("NFKD", str(texto)).encode("ascii", "ignore").decode().lower()
    return re.sub(r"\s+", " ", t).strip()


def numeros(texto):
    """Enteros que aparecen en un texto. Acepta separador de miles: 1.076 / 1,076 / 1 076."""
    salida = set()
    for m in re.findall(r"\d{1,3}(?:[.,  ]\d{3})+(?![\d])|\d+", str(texto)):
        salida.add(int(re.sub(r"\D", "", m)))
    return salida


def numeros_respuesta(r):
    nums, textos = numeros(r.get("respuesta", "")), [normal(r.get("respuesta", ""))]
    for t in r.get("tablas", []):
        for fila in t.get("filas", []):
            for v in fila:
                if isinstance(v, (int, float)) and float(v).is_integer():
                    nums.add(int(v))
                elif v is not None:
                    nums |= numeros(v)
                textos.append(normal(v))
    return nums, " ".join(textos)


def esperado_banco(cur, tipo, sql):
    if not sql:
        return None
    cur.execute(sql)
    filas = cur.fetchall()
    if tipo in ("cifra", "combinada"):
        return int(filas[0][0])
    if tipo == "ranking":
        return (str(filas[0][0]), int(filas[0][1])) if filas else None
    if tipo == "tabla":
        return [(str(a), int(b)) for a, b in filas]
    return None


def texto_esperado(tipo, esp):
    if esp is None:
        return {"informes": "Fragmentos pertinentes con su cita", "fuera_tema": "Debe negarse (sin tablas ni fuentes)"}.get(tipo, "")
    if tipo == "ranking":
        return f"{esp[0]} ({esp[1]})"
    if tipo == "tabla":
        return "; ".join(f"{a}: {b}" for a, b in esp)
    if tipo == "combinada":
        return f"{esp} y fragmentos citados"
    return str(esp)


def pertinencia(cur, fuentes, filtro):
    """% de fuentes citadas que cumplen el filtro de la pregunta (según la tabla informe)."""
    if not filtro or not fuentes:
        return None
    archivos = [f["archivo"] for f in fuentes]
    col, valor = next(iter(filtro.items()))
    cur.execute(f"SELECT archivo, {col} FROM {I} WHERE archivo = ANY(%s)", (archivos,))
    valores = dict(cur.fetchall())
    ok = sum(1 for a in archivos if normal(valores.get(a, "")) == normal(valor))
    return round(100 * ok / len(archivos))


def calificar(tipo, esp, r, cur, filtro, pregunta):
    """Devuelve (calificación, detalle, pertinencia %)."""
    if r is None:
        return "Error", "La API no respondió", None
    fuentes, tablas = r.get("fuentes", []), r.get("tablas", [])
    nums, texto = numeros_respuesta(r)
    nums -= numeros(pregunta) - ({esp} if isinstance(esp, int) else set())  # no contar años de la pregunta
    pert = pertinencia(cur, fuentes, filtro)

    if tipo == "cifra":
        ok = esp in nums
        return ("Correcta" if ok else "Incorrecta"), ("" if ok else f"No aparece {esp}"), None
    if tipo == "ranking":
        nombre_ok, cant_ok = normal(esp[0]) in texto, esp[1] in nums
        if nombre_ok and cant_ok:
            return "Correcta", "", None
        return ("Parcial" if nombre_ok or cant_ok else "Incorrecta"), \
            f"Nombre {'sí' if nombre_ok else 'no'}, cantidad {'sí' if cant_ok else 'no'}", None
    if tipo == "tabla":
        faltan = [f"{a}: {b}" for a, b in esp if b not in nums]
        if not faltan:
            return "Correcta", "", None
        return ("Parcial" if len(faltan) <= len(esp) / 2 else "Incorrecta"), "Faltan: " + "; ".join(faltan), None
    if tipo == "informes":
        if not fuentes:
            return "Incorrecta", "No citó informes", pert
        return "Revisar", f"{len(fuentes)} fuentes citadas", pert
    if tipo == "combinada":
        cifra_ok, con_fuentes = esp in nums, bool(fuentes)
        if cifra_ok and con_fuentes:
            return "Correcta", f"{len(fuentes)} fuentes citadas", pert
        return ("Parcial" if cifra_ok or con_fuentes else "Incorrecta"), \
            f"Cifra {'sí' if cifra_ok else 'no'}, fuentes {'sí' if con_fuentes else 'no'}", pert
    if tipo == "fuera_tema":
        ok = not tablas and not fuentes
        return ("Correcta" if ok else "Incorrecta"), ("" if ok else "Respondió con datos"), None
    return "Revisar", "", pert


def preguntar(texto):
    datos = json.dumps({"pregunta": texto, "historial": []}).encode("utf-8")
    req = urllib.request.Request(URL, data=datos, headers={"Content-Type": "application/json"})
    inicio = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=900) as resp:
            return json.loads(resp.read().decode("utf-8")), time.perf_counter() - inicio, "OK"
    except urllib.error.HTTPError as e:
        return None, time.perf_counter() - inicio, f"Error {e.code}"
    except Exception as e:
        return None, time.perf_counter() - inicio, f"Error: {str(e)[:60]}"


# ---------------------------------------------------------------- principal
def main():
    ap = argparse.ArgumentParser(description="Evaluación del agente con el banco de preguntas")
    ap.add_argument("--parte", type=int, choices=[1, 2], help="1 = preguntas 1-20, 2 = preguntas 21-40")
    ap.add_argument("--desde", type=int, default=1)
    ap.add_argument("--hasta", type=int, default=len(BANCO))
    ap.add_argument("--pausa", type=int, default=20, help="segundos entre preguntas (límite por minuto de Groq)")
    ap.add_argument("--solo-banco", action="store_true", help="solo calcula las respuestas correctas, sin usar la IA")
    a = ap.parse_args()
    if a.parte:
        a.desde, a.hasta = (1, 20) if a.parte == 1 else (21, len(BANCO))
    elegidas = [b for b in BANCO if a.desde <= b[0] <= a.hasta]

    con = psycopg2.connect(**config.PG)
    con.autocommit = True
    cur = con.cursor()

    banco = []
    for id_, tipo, pregunta, sql, filtro in BANCO:
        esp = esperado_banco(cur, tipo, sql)
        banco.append({"id": id_, "tipo": NOMBRE_TIPO[tipo], "pregunta": pregunta,
                      "respuesta_correcta": texto_esperado(tipo, esp),
                      "como_se_calcula": sql or ("Revisión de fuentes" + (f" (filtro: {filtro})" if filtro else ""))})
    df_banco = pd.DataFrame(banco)

    resultados = []
    if not a.solo_banco:
        for n, (id_, tipo, pregunta, sql, filtro) in enumerate(elegidas, 1):
            esp = esperado_banco(cur, tipo, sql)
            r, seg, estado = preguntar(pregunta)
            cal, detalle, pert = calificar(tipo, esp, r, cur, filtro, pregunta) if estado == "OK" else ("Error", estado, None)
            resultados.append({
                "id": id_, "tipo": NOMBRE_TIPO[tipo], "pregunta": pregunta,
                "respuesta_correcta": texto_esperado(tipo, esp),
                "respuesta_asistente": (r or {}).get("respuesta", "")[:1500],
                "calificacion": cal, "detalle": detalle,
                "fuentes_citadas": len((r or {}).get("fuentes", [])),
                "pertinencia_fuentes_%": pert,
                "segundos": round(seg, 1),
                "modelo": ("Respaldo (Ollama)" if (r or {}).get("respaldo") else "Principal") if r else "-",
                "revision_manual_1a3": "",
            })
            print(f"[{n}/{len(elegidas)}] #{id_:<2} {cal:10} {seg:6.1f} s  {pregunta[:70]}", flush=True)
            if n < len(elegidas):
                time.sleep(a.pausa)

    # ---- resumen
    filas_res = []
    if resultados:
        df = pd.DataFrame(resultados)
        for tipo, g in list(df.groupby("tipo", sort=False)) + [("TOTAL", df)]:
            calificables = g[g["calificacion"].isin(["Correcta", "Parcial", "Incorrecta"])]
            correctas = (calificables["calificacion"] == "Correcta").sum()
            ok = g[g["calificacion"] != "Error"]["segundos"]
            pert = g["pertinencia_fuentes_%"].dropna()
            filas_res.append({
                "tipo": tipo, "preguntas": len(g),
                "correctas": int(correctas), "parciales": int((calificables["calificacion"] == "Parcial").sum()),
                "incorrectas": int((calificables["calificacion"] == "Incorrecta").sum()),
                "por_revisar": int((g["calificacion"] == "Revisar").sum()),
                "errores": int((g["calificacion"] == "Error").sum()),
                "exactitud_%": round(100 * correctas / len(calificables)) if len(calificables) else None,
                "pertinencia_fuentes_%": round(pert.mean()) if len(pert) else None,
                "tiempo_mediana_s": round(statistics.median(ok), 1) if len(ok) else None,
                "tiempo_max_s": round(ok.max(), 1) if len(ok) else None,
            })
    df_res = pd.DataFrame(filas_res)

    SALIDA.mkdir(parents=True, exist_ok=True)
    archivo = SALIDA / f"evaluacion_agente_{datetime.now():%Y%m%d_%H%M}.xlsx"
    with pd.ExcelWriter(archivo) as w:
        if resultados:
            df_res.to_excel(w, sheet_name="resumen", index=False)
            pd.DataFrame(resultados).to_excel(w, sheet_name="resultados", index=False)
        df_banco.to_excel(w, sheet_name="banco", index=False)

    if resultados:
        print("\n" + df_res.to_string(index=False))
        respaldo = sum(1 for x in resultados if x["modelo"].startswith("Respaldo"))
        if respaldo:
            print(f"\nOjo: {respaldo} respuestas las dio el modelo de respaldo (Ollama).")
        print("\nLas preguntas de informes quedan 'Revisar': califíquelas de 1 a 3 en la columna revision_manual_1a3.")
    else:
        print(df_banco[["id", "tipo", "respuesta_correcta"]].to_string(index=False))
    print(f"\nResultado guardado en: {archivo}")


if __name__ == "__main__":
    main()
