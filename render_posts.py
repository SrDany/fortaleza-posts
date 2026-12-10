#!/usr/bin/env python3
"""Fortaleza Estampados: genera las fotos para redes (montaje por capas) desde el Google Sheet.

Usa fotos reales de camiseta, polo y hoodie (assets/fotos): tine la tela y pone el diseno PNG encima.
Por cada fila con columna `diseno` crea posts/<id>.jpg (1080x1080).
Solo re-renderiza lo nuevo o lo que cambio (manifest.json guarda una huella por fila).

Variables de entorno:
  SHEET_CSV_URL  (opcional) URL del CSV publicado del Sheet. Si falta, se usa el del sitio.
"""
import csv
import hashlib
import io
import json
import os
import re
import sys
import urllib.parse
import urllib.request

import cv2
import numpy as np
from PIL import Image

RAIZ = os.path.dirname(os.path.abspath(__file__))
# Fotos base (assets/fotos). caja = zona del estampado (x, y, ancho, alto) en px de la foto.
# logo = zona de la marca en el cuello, que conserva su dorado al cambiar el color.
BASES = {
    "tee":  dict(caja=(450, 285, 350, 450), logo=(570, 128, 684, 198)),
    "polo": dict(caja=(480, 500, 310, 370), logo=(586, 208, 676, 270)),
    "saco": dict(caja=(472, 570, 320, 265), logo=(582, 226, 680, 288)),
}
SALIDA = 1080
# CSV publicado del Sheet "productos" (el mismo que usa el sitio). Se puede sobreescribir con la variable SHEET_CSV_URL.
SHEET_CSV_POR_DEFECTO = (
    "https://docs.google.com/spreadsheets/d/e/"
    "2PACX-1vSW8cZeRPj4JAFbjGqg2SmZzyiKmwRvQfSBZrGI6gwCpJbL1YaEAio6fXOhjgpntojFaXRwDK-9PY89/pub?gid=0&single=true&output=csv"
)
SHEET_ID = "1nIi3iAz0ViVROLgNgG13yethEja43xr3PukkXtvbd2M"
VERSION_RENDER = "3"  # subelo si cambias el aspecto del montaje para re-renderizar todo

with open(os.path.join(RAIZ, "colores.json"), encoding="utf-8") as f:
    COLORES = json.load(f)
COLORES_LC = {k.strip().lower(): v for k, v in COLORES.items()}


def base_de_fila(familia, nombre):
    """Igual que baseDeLinea() de capas.js."""
    familia = (familia or "").strip().lower()
    if familia == "buzo":
        return "saco"
    if familia == "polo" or re.search(r"polo", nombre or "", re.I):
        return "polo"
    return "tee"


def num(v, defecto):
    try:
        v = float(str(v).replace(",", ".").strip())
        return v
    except (ValueError, AttributeError):
        return defecto


def luminosidad(hexc):
    r, g, b = [int(hexc[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def abrir_diseno(ruta):
    if re.match(r"^https?://", ruta, re.I):
        url = urllib.parse.quote(ruta, safe=":/%?&=#")
        req = urllib.request.Request(url, headers={"User-Agent": "fortaleza-posts/1.0"})
        with urllib.request.urlopen(req, timeout=60) as r:
            return Image.open(io.BytesIO(r.read())).convert("RGBA")
    return Image.open(ruta).convert("RGBA")


def render(base, diseno, hexc, escala=1.0, dx=0.0, dy=0.0):
    """Foto real de la prenda: se tine la tela, se pone el diseno con los pliegues y se respeta el fondo."""
    B = BASES[base]
    ruta = os.path.join(RAIZ, "assets", "fotos")
    foto = cv2.imread(os.path.join(ruta, f"{base}.jpg"))
    masc = cv2.imread(os.path.join(ruta, f"{base}_mascara.png"), cv2.IMREAD_GRAYSCALE)
    if foto is None or masc is None:
        raise FileNotFoundError(f"faltan las fotos base de {base} en assets/fotos")
    a = masc.astype(np.float32)[..., None] / 255
    H, W = masc.shape
    original = foto.astype(np.float32) / 255
    L = cv2.cvtColor(foto, cv2.COLOR_BGR2GRAY).astype(np.float32) / 255
    sh = L / np.percentile(L[a[..., 0] > 0.9], 85)  # sombras y pliegues

    c = np.array([int(hexc[i:i + 2], 16) for i in (5, 3, 1)], dtype=np.float32) / 255  # BGR
    lum = luminosidad(hexc)
    if c.min() > 0.94:  # blanco: la foto tal cual
        col = original.copy()
    else:
        detalle = sh - cv2.GaussianBlur(sh, (0, 0), 25)
        col = (c * (np.clip(sh, 0, 1.08) ** (1.0 + 0.25 * lum))[..., None]
               + ((1 - lum) ** 2 * (0.35 * detalle + 0.10 * np.clip(sh - 0.75, 0, None)))[..., None])
        x0, y0, x1, y1 = B["logo"]
        zona = foto[y0:y1, x0:x1]
        sat = cv2.cvtColor(zona, cv2.COLOR_BGR2HSV)[..., 1]
        alfa = np.clip((sat.astype(np.float32) - 35) / 90, 0, 1)[..., None]
        oro = np.median(zona[sat > 140], axis=0).astype(np.float32) / 255
        lum_oro = float(oro @ np.array([0.0722, 0.7152, 0.2126], dtype=np.float32))
        if abs(lum_oro - lum) < 0.22:  # poco contraste: aclarar u oscurecer el logo
            claro = np.array([0.62, 0.88, 0.98], dtype=np.float32)
            oro = oro * 0.3 + claro * 0.7 if lum < 0.55 else oro * 0.55
        col[y0:y1, x0:x1] = col[y0:y1, x0:x1] * (1 - alfa) + oro * alfa

    x, y, bw, bh = B["caja"]
    e = escala if escala and escala > 0 else 1.0
    cx = x + bw / 2 + dx / 100 * W
    top = y + dy / 100 * H
    k = min(bw * e / diseno.width, bh * e / diseno.height)  # object-fit: contain
    nw, nh = max(1, round(diseno.width * k)), max(1, round(diseno.height * k))
    lienzo = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    lienzo.paste(diseno.resize((nw, nh), Image.LANCZOS), (round(cx - nw / 2), round(top)))
    capa = np.array(lienzo, dtype=np.float32)[..., [2, 1, 0, 3]] / 255
    capa[..., :3] *= capa[..., 3:4]  # alfa premultiplicado: sin bordes oscuros
    suave = cv2.GaussianBlur(L, (0, 0), 6)
    yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
    capa = cv2.remap(capa, xx + cv2.Sobel(suave, cv2.CV_32F, 1, 0) * 22,
                     yy + cv2.Sobel(suave, cv2.CV_32F, 0, 1) * 22, cv2.INTER_LINEAR)
    al = capa[..., 3:4]
    col = col * (1 - al) + capa[..., :3] * (np.clip(sh, 0, 1.03) ** 1.1)[..., None]

    out = original * (1 - a) + np.clip(col, 0, 1) * a
    out = cv2.resize((np.clip(out, 0, 1) * 255).astype(np.uint8), (SALIDA, SALIDA), interpolation=cv2.INTER_AREA)
    return Image.fromarray(cv2.cvtColor(out, cv2.COLOR_BGR2RGB))


def descargar(url):
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
        "Accept": "text/csv,*/*;q=0.8",
    })
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.status, r.geturl(), r.read().decode("utf-8-sig", errors="replace")


def candidatos(origen):
    """Direcciones a probar, en orden. Si la primera devuelve HTML (no CSV), se sigue con la siguiente."""
    lista = []
    if origen:
        lista.append(origen)
    lista += [
        SHEET_CSV_POR_DEFECTO,
        f"https://docs.google.com/spreadsheets/d/{SHEET_ID}/export?format=csv&gid=0",
        f"https://docs.google.com/spreadsheets/d/{SHEET_ID}/gviz/tq?tqx=out:csv&gid=0",
    ]
    vistos = []
    for u in lista:
        if u not in vistos:
            vistos.append(u)
    return vistos


def leer_filas(origen):
    if not re.match(r"^https?://", origen or "", re.I):
        with open(origen, encoding="utf-8-sig") as f:
            return list(csv.DictReader(io.StringIO(f.read())))
    for url in candidatos(origen):
        corto = url.split("?")[0][-60:]
        try:
            estado, final, texto = descargar(url)
        except Exception as ex:
            print(f"  x {corto}: {ex}")
            continue
        inicio = texto.lstrip()[:15].lower()
        if inicio.startswith("<!doctype") or inicio.startswith("<html"):
            print(f"  x {corto}: devolvio una pagina HTML (estado {estado}); el Sheet no esta publico para esta direccion")
            continue
        print(f"  ok {corto}: CSV recibido ({len(texto)} caracteres)")
        return list(csv.DictReader(io.StringIO(texto)))
    sys.exit("ERROR: ninguna direccion devolvio el CSV. En Google Sheets: Compartir > Acceso general > "
             "'Cualquier persona con el enlace' (lector), y Archivo > Compartir > Publicar en la web > CSV.")


def nombre_archivo(id_):
    return re.sub(r"[^A-Za-z0-9_-]+", "-", id_.strip()).strip("-")


def main():
    origen = os.environ.get("SHEET_CSV_URL") or (sys.argv[1] if len(sys.argv) > 1 else "") or SHEET_CSV_POR_DEFECTO
    carpeta = os.path.join(RAIZ, "posts")
    os.makedirs(carpeta, exist_ok=True)
    ruta_manifest = os.path.join(RAIZ, "manifest.json")
    manifest = json.load(open(ruta_manifest, encoding="utf-8")) if os.path.exists(ruta_manifest) else {}

    hechos, omitidos, errores = 0, 0, 0
    filas = leer_filas(origen)
    encabezados = [k for k in (filas[0].keys() if filas else []) if isinstance(k, str)]
    print(f"Encabezados recibidos: {encabezados}")
    con_id = sum(1 for f in filas if (f.get("id") or "").strip())
    con_diseno = sum(1 for f in filas if (f.get("id") or "").strip() and (f.get("diseno") or "").strip())
    print(f"Filas leidas: {len(filas)} | con id: {con_id} | con id y diseno: {con_diseno}")
    for fila in filas:
        # DictReader guarda las celdas sobrantes bajo la clave None (como lista): se ignoran
        fila = {k.strip().lower(): (v or "").strip() for k, v in fila.items() if isinstance(k, str)}
        id_, diseno_url = fila.get("id", ""), fila.get("diseno", "")
        if not id_ or not diseno_url:
            continue  # fila sin diseno por capas: no hay montaje que hacer
        archivo = nombre_archivo(id_) + ".jpg"
        color_nombre = fila.get("color", "") or "Blanco"
        hexc = COLORES_LC.get(color_nombre.lower())
        if not hexc:
            print(f"AVISO {id_}: color '{color_nombre}' no existe en la paleta; uso Blanco")
            hexc = COLORES_LC["blanco"]
        base = base_de_fila(fila.get("familia"), fila.get("nombre"))
        escala, dx, dy = num(fila.get("escala"), 1.0), num(fila.get("dx"), 0.0), num(fila.get("dy"), 0.0)
        huella = hashlib.sha1(json.dumps([VERSION_RENDER, diseno_url, hexc, base, escala, dx, dy]).encode()).hexdigest()
        if manifest.get(archivo) == huella and os.path.exists(os.path.join(carpeta, archivo)):
            omitidos += 1
            continue
        try:
            img = render(base, abrir_diseno(diseno_url), hexc, escala, dx, dy)
            img.save(os.path.join(carpeta, archivo), "JPEG", quality=90, optimize=True)
            manifest[archivo] = huella
            hechos += 1
            print(f"OK   {id_} -> posts/{archivo} ({base}, {color_nombre})")
        except Exception as ex:  # una fila mala no debe frenar las demas
            errores += 1
            print(f"ERROR {id_}: {ex}")

    with open(ruta_manifest, "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=1, sort_keys=True)
    print(f"Listo: {hechos} nuevas/actualizadas, {omitidos} sin cambios, {errores} con error")
    if not (hechos or omitidos):
        # Nada procesado: que la corrida falle en rojo en vez de quedar "verde" sin hacer nada
        print("ATENCION: no se proceso ninguna fila. Revisa que el CSV publicado tenga las columnas "
              "id y diseno (arriba salen los encabezados que se recibieron).")
        sys.exit(1)


if __name__ == "__main__":
    main()
