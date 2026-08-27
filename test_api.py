import requests
import json
from datetime import datetime

def test_red_electrica_v2():
    print("--- Iniciando prueba de API REData (Version Resiliente) ---")
    
    fecha_hoy = datetime.now().strftime("%Y-%m-%d")
    
    # Endpoint simplificado
    url = "https://apidatos.ree.es/es/datos/mercados/precios-mercado-tiempo-real"
    
    parametros = {
        "start_date": f"{fecha_hoy}T00:00",
        "end_date": f"{fecha_hoy}T23:59",
        "time_trunc": "hour"
    }

    # CRÍTICO: Añadimos cabeceras de navegador para evitar el bloqueo 500
    headers = {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Accept": "application/json, text/plain, */*"
    }

    try:
        response = requests.get(url, params=parametros, headers=headers, timeout=15)
        
        if response.status_code == 200:
            data = response.json()
            # Intentamos extraer el PVPC
            serie_pvpc = next((item for item in data.get('included', []) 
                             if "PVPC" in item['attributes']['title']), None)
            
            if serie_pvpc:
                valores = serie_pvpc['attributes']['values']
                print(f"✅ ¡Conseguido! {len(valores)} precios recuperados.")
                print(f"Precio actual ({valores[0]['datetime'][11:16]}): {valores[0]['value']} €/MWh")
            else:
                print("⚠️ Conectó pero no se encontró la serie PVPC.")
        else:
            print(f"❌ Error {response.status_code}. El servidor sigue rechazando la petición.")
            
    except Exception as e:
        print(f"❌ Error de conexión: {e}")

if __name__ == "__main__":
    test_red_electrica_v2()