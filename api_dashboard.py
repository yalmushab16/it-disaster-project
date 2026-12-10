import os
import json
import struct
import urllib.request
import urllib.parse
from datetime import datetime, timezone, timedelta
from flask import Flask, jsonify, send_from_directory

# ==============================================================================
SUPABASE_URL = "https://aamhaffelzmuvjcxevff.supabase.co"
SUPABASE_KEY = os.environ.get("SUPABASE_KEY", "MASUKKAN_SECRET_KEY_SUPABASE").strip()
# ==============================================================================# ==============================================================================

WIB = timezone(timedelta(hours=7))

app = Flask(__name__, static_folder=".")


def fetch_table(table_or_view, select="*", order=None, limit=None):
    if not SUPABASE_KEY or "MASUKKAN_" in SUPABASE_KEY:
        raise RuntimeError("SUPABASE_KEY belum diisi pada baris ke-11 file api_dashboard.py atau environment variable.")
    params = {"select": select}
    if order:
        params["order"] = order
    if limit:
        params["limit"] = str(limit)
    url = f"{SUPABASE_URL}/rest/v1/{table_or_view}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(
        url,
        headers={
            "apikey": SUPABASE_KEY,
            "Authorization": f"Bearer {SUPABASE_KEY}",
            "Accept": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


def parse_ewkb_hex(hex_str):
    data = bytes.fromhex(hex_str)

    def read_geom(offset):
        endian = "<" if data[offset] == 1 else ">"
        offset += 1
        gtype = struct.unpack(endian + "I", data[offset:offset + 4])[0]
        offset += 4
        has_srid = bool(gtype & 0x20000000)
        base_type = gtype & 0xFF
        if has_srid:
            offset += 4
        if base_type == 1:
            x, y = struct.unpack(endian + "dd", data[offset:offset + 16])
            return {"type": "Point", "coordinates": [x, y]}, offset + 16
        elif base_type == 2:
            n_pts = struct.unpack(endian + "I", data[offset:offset + 4])[0]
            offset += 4
            pts = []
            for _ in range(n_pts):
                x, y = struct.unpack(endian + "dd", data[offset:offset + 16])
                offset += 16
                pts.append([x, y])
            return {"type": "LineString", "coordinates": pts}, offset
        elif base_type == 3:
            n_rings = struct.unpack(endian + "I", data[offset:offset + 4])[0]
            offset += 4
            rings = []
            for _ in range(n_rings):
                n_pts = struct.unpack(endian + "I", data[offset:offset + 4])[0]
                offset += 4
                pts = []
                for _ in range(n_pts):
                    x, y = struct.unpack(endian + "dd", data[offset:offset + 16])
                    offset += 16
                    pts.append([x, y])
                rings.append(pts)
            return {"type": "Polygon", "coordinates": rings}, offset
        elif base_type == 6:
            n_polys = struct.unpack(endian + "I", data[offset:offset + 4])[0]
            offset += 4
            polys = []
            for _ in range(n_polys):
                poly, offset = read_geom(offset)
                polys.append(poly["coordinates"])
            return {"type": "MultiPolygon", "coordinates": polys}, offset
        return None, offset

    geom, _ = read_geom(0)
    return geom


def normalize_geojson(rows):
    out = []
    for r in rows:
        item = dict(r)
        g = item.get("geom")
        if isinstance(g, dict):
            item["geojson"] = g
        elif isinstance(g, str):
            if g.startswith("{"):
                item["geojson"] = json.loads(g)
            else:
                try:
                    item["geojson"] = parse_ewkb_hex(g)
                except Exception:
                    item["geojson"] = None
        else:
            item["geojson"] = None
        out.append(item)
    return out


def safe_fetch(name, select="*", order=None, limit=None):
    try:
        return fetch_table(name, select=select, order=order, limit=limit)
    except Exception:
        return []

@app.route("/")
def index():
    return send_from_directory(".", "index.html")


@app.route("/api/dashboard")
def api_dashboard():
    now_wib = datetime.now(WIB).strftime("%d %b %Y, %H:%M:%S WIB")
    try:
        titik = normalize_geojson(safe_fetch("titik_sungai", limit=1))
        desa = normalize_geojson(safe_fetch("desa"))
        zona = normalize_geojson(safe_fetch("zona_genangan"))
        fasilitas = normalize_geojson(safe_fetch("fasilitas"))

        desa_terdampak = safe_fetch("v_desa_terdampak", order="luas_genangan_ha.desc")
        fasilitas_dekat = safe_fetch("v_fasilitas_dekat_genangan", order="jarak_meter.asc")
        zona_waspada = safe_fetch("v_desa_zona_waspada", order="jarak_dari_sungai_m.asc")
        debit_rows = safe_fetch("debit_harian", limit=15)
        sensor_rows = safe_fetch("sensor_reading", limit=8)

        ambang = float(titik[0]["ambang_debit_m3s"]) if titik and titik[0].get("ambang_debit_m3s") else 6.03

        debit_terkini = 6.45
        tanggal_debit = "Data Historis GloFAS"
        if debit_rows:
            sample = debit_rows[-1]
            for k, v in sample.items():
                if any(w in k.lower() for w in ["debit", "discharge", "nilai", "value"]) and isinstance(v, (int, float)):
                    debit_terkini = round(float(v), 2)
                if any(w in k.lower() for w in ["tgl", "tanggal", "date", "waktu"]) and v is not None:
                    tanggal_debit = str(v)

        if debit_terkini >= ambang * 1.25:
            status_level = "AWAS"
            status_icon = "🚨"
            status_desc = f"Debit melampaui ambang kritis ({ambang} m³/s). Evakuasi zona bantaran."
        elif debit_terkini >= ambang:
            status_level = "SIAGA"
            status_icon = "⚠️"
            status_desc = f"Debit melewati ambang siaga P90 ({ambang} m³/s). Pantau pintu air & posko."
        else:
            status_level = "WASPADA"
            status_icon = "🔔"
            status_desc = f"Debit mendekati ambang siaga P90 ({ambang} m³/s). Kesiapsiagaan aktif."

        return jsonify({
            "status": "ok",
            "waktu_wib": now_wib,
            "mode_data": "SIMULASI & HISTORIS TERKALIBRASI",
            "hidrologi": {
                "stasiun": titik[0]["nama"] if titik else "Sintang (GloFAS)",
                "debit_m3s": debit_terkini,
                "ambang_m3s": ambang,
                "dasar_ambang": titik[0]["dasar_ambang"] if titik else "Persentil ke-90 debit historis GloFAS Sintang (2015-2026)",
                "referensi_waktu": tanggal_debit,
                "level": status_level,
                "icon": status_icon,
                "deskripsi": status_desc,
                "jumlah_sensor_reading": len(sensor_rows),
            },
            "spasial": {
                "titik_sungai": titik,
                "desa": desa,
                "zona_genangan": zona,
                "fasilitas": fasilitas,
            },
            "analisis": {
                "desa_terdampak": desa_terdampak,
                "fasilitas_dekat": fasilitas_dekat,
                "zona_waspada": zona_waspada,
            },
        })
    except Exception as exc:
        return jsonify({"status": "error", "message": str(exc), "waktu_wib": now_wib}), 500


if __name__ == "__main__":
    if "MASUKKAN_" in SUPABASE_KEY or not SUPABASE_KEY:
        print("\n[PERINGATAN] Kamu belum mengisi SUPABASE_KEY di baris ke-11 api_dashboard.py!\n")
    else:
        print("\nDashboard Sintang berjalan di: http://127.0.0.1:5000\n")
        app.run(host="127.0.0.1", port=5000, debug=False)