"""Edição do texto do PDF (comandos "lines" e "edit" do modo servidor).

Texto de verdade: ver texto_pdf.py (reescreve com a fonte do próprio PDF).
Texto em imagem (escaneado): a linha vem do OCR; a edição repinta o papel e escreve por cima.
"""
import itertools

import pymupdf

import texto_pdf as tp
from fontes import FonteNova, estilo, parecida, sem_prefixo


def _cores_da_area(page, area):
    """Cor do papel (lida numa faixa ao redor da linha) e da tinta (pixels mais escuros dentro dela)."""
    fora = area + (-4, -4, 4, 4)
    pix = page.get_pixmap(clip=fora, dpi=150, colorspace=pymupdf.csRGB, alpha=False)
    k = 150 / 72
    ix0, iy0 = (area.x0 - fora.x0) * k, (area.y0 - fora.y0) * k
    ix1, iy1 = (area.x1 - fora.x0) * k, (area.y1 - fora.y0) * k
    borda, dentro = [], []
    for y in range(pix.height):
        for x in range(pix.width):
            c = pix.pixel(x, y)
            (dentro if ix0 <= x <= ix1 and iy0 <= y <= iy1 else borda).append(c)
    if not dentro:
        return (1, 1, 1), (0, 0, 0)

    def mediana(cs):
        return tuple(sorted(c[i] for c in cs)[len(cs) // 2] / 255 for i in range(3))

    # papel: a cor mais comum na faixa ao redor (ignora traços que encostem)
    borda.sort(key=sum)
    papel = mediana(borda[len(borda) // 4:] if sum(borda[len(borda) // 2]) > 380 else borda)
    # tinta: o que mais se afasta do papel, seja mais escuro ou mais claro (texto branco em faixa colorida)
    dentro.sort(key=lambda c: -sum(abs(c[i] / 255 - papel[i]) for i in range(3)))
    tinta = mediana(dentro[: max(1, len(dentro) // 12)])
    return papel, tinta


_DESCE = set("gjpqyçQ,;()[]{}|/")


def _tinta(pix):
    import numpy as np
    a = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width)
    if np.median(a) < 128:
        a = 255 - a  # texto claro em fundo escuro
    return a < 140


def _base(page, area) -> float:
    """Linha de base lida dos pixels: a última faixa com bastante tinta (pernas de "g", "p", "ç" têm pouca)."""
    a = _tinta(page.get_pixmap(clip=area, dpi=300, colorspace=pymupdf.csGRAY, alpha=False))
    faixas = a.sum(axis=1)
    cheias = [i for i, n in enumerate(faixas) if n > faixas.max() * 0.35]
    return area.y0 + (cheias[-1] + 1) * 72 / 300 if cheias and faixas.max() > 0 else area.y1 - area.height * 0.2


def _encaixe(a, b) -> float:
    """Maior semelhança (interseção/união da tinta) entre a e b, testando deslocamentos de até 3 px."""
    import numpy as np
    h, w = min(a.shape[0], b.shape[0]), min(a.shape[1], b.shape[1])
    if h < 4 or w < 4:
        return 0.0
    melhor = 0.0
    for dy in range(-3, 4):
        for dx in range(-3, 4):
            ys, yd = (slice(max(0, dy), h + min(0, dy)), slice(max(0, -dy), h + min(0, -dy)))
            xs, xd = (slice(max(0, dx), w + min(0, dx)), slice(max(0, -dx), w + min(0, -dx)))
            pa, pb = a[:h, :w][ys, xs], b[:h, :w][yd, xd]
            uniao = np.logical_or(pa, pb).sum()
            if uniao:
                melhor = max(melhor, np.logical_and(pa, pb).sum() / uniao)
    return float(melhor)


def _fonte_parecida(page, area: pymupdf.Rect, ref: str):
    """Desenha o texto original em cada fonte candidata, no tamanho que ocupa a mesma largura,
    e compara com os pixels do escaneado. Fica com a mais parecida (família, negrito, tamanho)."""
    dpi = 150
    a = _tinta(page.get_pixmap(clip=area, dpi=dpi, colorspace=pymupdf.csGRAY, alpha=False))
    desce = any(c in _DESCE for c in ref)
    notas = {}
    for fam, negrito, nome in (("serif", False, "tiro"), ("serif", True, "tibo"), ("sans", False, "helv"), ("sans", True, "hebo")):
        larg1 = pymupdf.Font(nome).text_length(ref, fontsize=1)
        if larg1 <= 0:
            continue
        tam = max(4.0, min(area.width / larg1, area.height * 1.6))
        tmp = pymupdf.open()
        pg = tmp.new_page(width=area.width, height=area.height)
        pg.insert_text((0, area.height - (tam * 0.21 if desce else tam * 0.02)), ref, fontsize=tam, fontname=nome)
        b = _tinta(pg.get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY, alpha=False))
        tmp.close()
        notas[(fam, negrito)] = (_encaixe(a, b), tam)
    if not notas:
        return "sans", False, area.height * 0.8
    # a digitalização (JPEG, borrão) engrossa os traços: negrito só com vantagem clara sobre o normal
    for fam in ("serif", "sans"):
        if (fam, True) in notas and (fam, False) in notas and notas[(fam, True)][0] < notas[(fam, False)][0] * 1.10:
            del notas[(fam, True)]
    (fam, negrito), (_, tam) = max(notas.items(), key=lambda kv: kv[1][0])
    return fam, negrito, tam


def _familia_da_pagina(page, contexto: list[dict]) -> str | None:
    """Votação entre várias linhas da página: documentos quase sempre usam uma só fonte no corpo."""
    votos = {"serif": 0, "sans": 0}
    for c in contexto[:10]:
        t = str(c.get("text", "")).strip()
        if len(t) < 6:
            continue
        fam, _, _ = _fonte_parecida(page, pymupdf.Rect(c["rect"]), t)
        votos[fam] += 1
    if not any(votos.values()):
        return None
    return max(votos, key=votos.get)


def _editar_escaneado(page, vista: pymupdf.Rect, texto: str, original: str, contexto: list[dict] | None = None,
                      mover: tuple[float, float] = (0.0, 0.0), muda: dict | None = None, largura: float | None = None, palavras: list | None = None) -> str:
    """Página escaneada: pinta a linha com a cor do papel (apagando os pixels da foto)
    e escreve o texto novo como texto de verdade, na cor da tinta."""
    muda = {k: v for k, v in (muda or {}).items() if v is not None}
    area = pymupdf.Rect(vista)  # como o usuário vê (a leitura dos pixels já vem girada); `real` é na página sem giro
    real = area * page.derotation_matrix if page.rotation else area
    d = _vetor(page, (1, 0))
    # tudo é lido da imagem ANTES de apagar a linha
    papel, tinta = _cores_da_area(page, area)
    ref = (original or texto).strip()
    fam, negrito, tam = _fonte_parecida(page, area, ref)
    fam_pagina = _familia_da_pagina(page, contexto or [])
    if fam_pagina and fam_pagina != fam:
        # a linha sozinha discordou da página: segue a página, recalculando o tamanho pela largura
        fam, negrito = fam_pagina, False
        nome = "tiro" if fam == "serif" else "helv"
        larg1 = pymupdf.Font(nome).text_length(ref, fontsize=1)
        if larg1 > 0:
            tam = area.width / larg1
    base = _base(page, area)
    recorte = fim = None
    novas, velhas = texto.split(" "), [p[0] for p in palavras or []]
    if velhas and not muda and "\n" not in texto and texto.strip() != original.strip() and mover == (0.0, 0.0):
        # só mexe nas palavras que mudaram: o começo fica como está e o fim é empurrado com os próprios pixels
        a = 0
        while a < min(len(novas), len(velhas)) and novas[a] == velhas[a]:
            a += 1
        z = 0
        while z < min(len(novas), len(velhas)) - a and novas[-1 - z] == velhas[-1 - z]:
            z += 1
        x_fim = palavras[-z][1] if z else None
        if a:
            x0 = palavras[a][1] if a < len(velhas) else palavras[-1][2] + tam * 0.27
            largura = largura - (x0 - area.x0) if largura else None
            area = pymupdf.Rect(x0, area.y0, max(area.x1, x0 + 1), area.y1)
        if z:
            fim = (x_fim, page.get_pixmap(clip=pymupdf.Rect(x_fim - 0.5, area.y0 - 1, area.x1 + 1, area.y1 + 1), dpi=300, colorspace=pymupdf.csRGB, alpha=False), area.x1)
        texto = " ".join(novas[a:len(novas) - z])
        real = area * page.derotation_matrix if page.rotation else area
    if mover != (0.0, 0.0) and texto.strip() == original.strip() and not muda:
        # só mudou de lugar: leva os próprios pixels, sem trocar a letra
        recorte = page.get_pixmap(clip=area + (-1, -1, 1, 1), dpi=300, colorspace=pymupdf.csRGB, alpha=False)
    page.add_redact_annot(real + (-1.5, -1.5, 1.5, 1.5), fill=papel)
    page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_PIXELS, graphics=pymupdf.PDF_REDACT_LINE_ART_NONE,
                          text=pymupdf.PDF_REDACT_TEXT_REMOVE)
    if not texto.strip() and fim is None:
        return ""
    if recorte is not None:
        page.insert_image(real + (-1, -1, 1, 1) + (*mover, *mover), pixmap=recorte, rotate=page.rotation)
        return ""
    tam = max(4.0, min(tam, area.height * 1.6))
    if muda.get("size"):
        tam = float(muda["size"])
    nome = muda.get("font") or {"serif": "Times New Roman", "mono": "Courier New"}.get(fam, "Arial")
    negrito = negrito if muda.get("bold") is None else bool(muda["bold"])
    arq = parecida(nome, 0, (), negrito, bool(muda.get("italic")))
    if not arq:
        raise ValueError("Nenhuma fonte disponível para escrever este texto.")
    f = FonteNova(*arq, extras="".join(sorted({c for c in texto if ord(c) > 255})))
    linhas_novas = [[c if f.tem(c) else "?" for c in l] for l in texto.split("\n")]
    maior = max(sum(f.largura(c) for c in l) for l in linhas_novas) * tam / 1000
    if fim and largura:
        largura = max(largura - (fim[2] - fim[0]) - tam * 0.27, tam)
    aviso, esc = "", 1.0
    if largura and maior > largura:
        # não cabe até o que vem ao lado: aperta as letras e, se precisar, diminui
        esc = max(0.88, largura / maior)
        if maior * esc > largura:
            tam *= max(0.6, largura / (maior * esc))
            aviso = "reduzido"
    if muda.get("color"):
        cor = int(muda["color"].lstrip("#"), 16)
    else:
        cor = sum(round(c * 255) << s for c, s in zip(tinta, (16, 8, 0)))
    itens = []
    # canto da linha (esquerda, base) levado para o sistema da escrita
    canto = pymupdf.Point(area.x0, base) * page.derotation_matrix if page.rotation else pymupdf.Point(area.x0, base)
    u0, v0 = tp._uv((canto.x + mover[0], canto.y + mover[1]), d)
    for i, l in enumerate(linhas_novas):
        u, v = u0, v0 + i * tam * 1.2
        for c in l:
            itens.append((f, c, u, v, tam, cor, esc, False, 255))
            u += f.largura(c) * tam * esc / 1000
    tp.desenhar(page, itens, d)
    if fim:
        x = area.x0 + (maior * esc * (largura / (maior * esc) if aviso and maior * esc > largura else 1) + tam * 0.27 if texto.strip() else 0)
        destino = pymupdf.Rect(x - 0.5, area.y0 - 1, x + fim[2] - fim[0] + 1, area.y1 + 1)
        page.insert_image(destino * page.derotation_matrix if page.rotation else destino, pixmap=fim[1], rotate=page.rotation)
    return aviso


def _vetor(page, mv) -> tuple[float, float]:
    """Deslocamento pedido na tela (coordenadas que o usuário vê) convertido para a página sem giro."""
    if not mv:
        return (0.0, 0.0)
    dx, dy = float(mv[0]), float(mv[1])
    if page.rotation:
        m = page.derotation_matrix
        a, b = pymupdf.Point(0, 0) * m, pymupdf.Point(dx, dy) * m
        return (b.x - a.x, b.y - a.y)
    return (dx, dy)


def _achar(blocos: list, e: dict):
    """O bloco que o usuário editou: mesma posição e, entre os próximos, o de texto mais parecido."""
    alvo, orig = pymupdf.Rect(e["rect"]), str(e.get("original", "")).strip()
    melhor = None
    for b in blocos:
        r = tp.caixa(b)
        dist = max(abs(a - c) for a, c in zip(r, alvo))
        if dist < 3 and (melhor is None or (b.texto.strip() != orig, dist) < melhor[0]):
            melhor = ((b.texto.strip() != orig, dist), b)
    return melhor[1] if melhor else None


def editar(entrada: str, saida: str, edicoes: list[dict]) -> dict:
    doc = pymupdf.open(entrada)
    try:
        if doc.needs_pass and not doc.authenticate(""):
            raise ValueError("PDF protegido por senha")
        avisos = []
        for e in edicoes:
            page = doc[int(e["page"])]
            e = dict(e)
            if page.rotation and not e.get("scanned"):
                e["rect"] = list(pymupdf.Rect(e["rect"]) * page.derotation_matrix)
            mover = _vetor(page, e.get("move"))
            texto, muda = str(e.get("text", "")), e.get("style") or {}
            if e.get("scanned"):
                avisos.append(_editar_escaneado(page, pymupdf.Rect(e["rect"]), texto, str(e.get("original", "")), e.get("context"),
                                                mover, muda, e.get("maxw"), e.get("words")))
                continue
            b = _achar(tp.ler_blocos(page), e)
            if b is None:
                raise ValueError("Não encontrei esse texto na página. Clique nele de novo.")
            avisos.append(tp.reescrever(page, b, texto, mover, muda, e.get("width"))["aviso"])
        doc.save(saida, garbage=3, deflate=True, encryption=pymupdf.PDF_ENCRYPT_NONE)
        return {"editadas": len(edicoes), "aviso": next((a for a in ("apertado", "reduzido") if a in avisos), "")}
    finally:
        doc.close()


def linhas(entrada: str, pagina: int, tessdata: str | None = None) -> list[dict]:
    """Textos editáveis de uma página, no sistema de coordenadas que o usuário vê."""
    doc = pymupdf.open(entrada)
    try:
        if doc.needs_pass:
            doc.authenticate("")
        page = doc[pagina]
        blocos = tp.ler_blocos(page)
        # texto cujo PDF não diz que letra é qual (copia como símbolos): só dá para ler por OCR
        bons = [b for b in blocos if sum(map(tp.ilegivel, b.texto)) <= len(b.texto) * tp._LIXO]
        ruins = len(bons) < len(blocos)
        out = [_saida(b, page) for b in bons]
        letras = sum(len(b.texto) for b in bons)
        area = abs(page.rect)
        foto = sum(abs(pymupdf.Rect(i["bbox"]) & page.cropbox) for i in page.get_image_info()) > area * 0.35
        if not (ruins or letras < 50 or (foto and letras < 900)):
            return out
        # página (ou parte dela) em imagem: usa a camada de OCR já gravada ou lê na hora
        ocr = _linhas_ocr(page, None)
        if not ocr and tessdata and (foto or ruins or page.get_drawings()):
            ocr = _ler_ocr(page, tessdata)
        ocupado = [pymupdf.Rect(l["bbox"]) for l in out]
        ocr = [l for l in ocr if not any(abs(pymupdf.Rect(l["bbox"]) & o) > abs(pymupdf.Rect(l["bbox"])) * 0.3 for o in ocupado)]
        _larguras_livres(ocr, ocupado, page)
        return out + ocr
    finally:
        doc.close()


def _saida(b, page) -> dict:
    r = tp.caixa(b)
    if page.rotation:
        r = r * page.rotation_matrix
    seq = b.sequencia()
    ref = max((l for l in b.linhas), key=lambda l: len(l.letras)).letras
    nome = max({l.fonte for l in ref}, key=lambda f: sum(x.fonte == f for x in ref))
    modelo = next(l for l in ref if l.fonte == nome)
    trechos = []
    for l in seq:
        tipo, n, i = estilo(l.fonte, l.flags)
        est = {"font": _css(l.fonte, l.flags), "family": tipo, "bold": n, "italic": i, "size": round(l.tam, 2), "color": "#%06x" % l.cor}
        if trechos and all(trechos[-1][k] == v for k, v in est.items()):
            trechos[-1]["text"] += l.c
        else:
            trechos.append({"text": l.c, **est})
    tipo, n, i = estilo(modelo.fonte, modelo.flags)
    varias = len(b.linhas) > 1
    return {"text": b.texto, "bbox": list(r), "size": modelo.tam, "bold": n, "italic": i, "family": tipo, "font": _css(modelo.fonte, modelo.flags),
            "color": "#%06x" % modelo.cor, "align": {"esq": "left", "dir": "right", "centro": "center", "just": "justify"}[b.alinha],
            "multi": varias, "leading": b.entrelinha, "indent": b.linhas[0].u0 - b.linhas[1].u0 if varias else 0,
            "maxw": (b.u1 - b.u0) if varias else _livre(b), "runs": trechos}


def _livre(b) -> float:
    if b.alinha == "dir":
        return b.u1 - b.livre_esq
    if b.alinha == "centro":
        m = (b.u0 + b.u1) / 2
        return 2 * min(m - b.livre_esq, b.livre_dir - m)
    return b.livre_dir - b.u0


def _css(nome: str, flags: int) -> str:
    """Fonte instalada que o quadro de edição deve usar na tela."""
    arq = parecida(sem_prefixo(nome), flags)
    return arq[2] if arq else "Arial"


def _ler_ocr(page, tessdata: str) -> list[dict]:
    if page.rotation:
        # o Tesseract precisa da página em pé: lê uma foto dela como o usuário vê
        tmp = pymupdf.open()
        pg = tmp.new_page(width=page.rect.width, height=page.rect.height)
        pg.insert_image(pg.rect, pixmap=page.get_pixmap(dpi=300, alpha=False))
        page = pg
    return _linhas_ocr(page, page.get_textpage_ocr(flags=0, language="por+eng", dpi=300, full=True, tessdata=tessdata))


def _linhas_ocr(page, textpage) -> list[dict]:
    out = []
    for b in page.get_text("rawdict", textpage=textpage)["blocks"]:
        for l in b.get("lines", []):
            spans = []
            for s in l["spans"]:
                if textpage is None and s.get("alpha", 255) != 0:
                    continue
                # um trecho por palavra, já nas coordenadas que o usuário vê
                for vazio, cs in itertools.groupby(s["chars"], key=lambda c: c["c"].isspace()):
                    cs = list(cs)
                    if vazio:
                        continue
                    r = pymupdf.Rect(cs[0]["bbox"])
                    for c in cs[1:]:
                        r |= pymupdf.Rect(c["bbox"])
                    spans.append({**{k: s[k] for k in ("font", "flags", "size", "color")}, "text": "".join(c["c"] for c in cs),
                                  "bbox": tuple(r * page.rotation_matrix if page.rotation else r)})
            out.extend(_linha(g) for g in _colunas(spans))
    return out


def _larguras_livres(ocr: list, ocupado: list, page):
    """Até onde cada linha do OCR pode crescer sem encostar na da direita."""
    caixas = [pymupdf.Rect(l["bbox"]) for l in ocr] + ocupado
    for l in ocr:
        r = pymupdf.Rect(l["bbox"])
        lim = page.rect.x1 - 15
        for o in caixas:
            if o.x0 >= r.x1 - 1 and min(o.y1, r.y1) - max(o.y0, r.y0) > r.height * 0.3:
                lim = min(lim, o.x0 - r.height * 0.3)
        l["maxw"] = max(lim - r.x0, r.width)


def _colunas(spans: list) -> list[list]:
    """Separa trechos da mesma linha que estão longe um do outro (colunas de tabela,
    "Nome: ...      Data: ..."), para cada pedaço ser editado sozinho."""
    if not spans:
        return []
    spans = sorted(spans, key=lambda s: s["bbox"][0])
    grupos = [[spans[0]]]
    for s in spans[1:]:
        ant = grupos[-1][-1]
        vao = s["bbox"][0] - ant["bbox"][2]
        if vao > max(ant["size"], s["size"]) * 1.6:
            grupos.append([s])
        else:
            grupos[-1].append(s)
    return grupos


def _linha(spans: list) -> dict:
    ref = max(spans, key=lambda s: len(s["text"]))
    fam, negrito, italico = estilo(ref["font"], ref["flags"])
    r = pymupdf.Rect(spans[0]["bbox"])
    for s in spans[1:]:
        r |= pymupdf.Rect(s["bbox"])
    # pedaços da mesma palavra (o OCR às vezes corta) voltam a ficar juntos
    palavras = []
    for s in spans:
        if palavras and s["bbox"][0] - palavras[-1][2] <= s["size"] * 0.1:
            palavras[-1] = [palavras[-1][0] + s["text"], palavras[-1][1], s["bbox"][2]]
        else:
            palavras.append([s["text"], s["bbox"][0], s["bbox"][2]])
    return {"text": " ".join(p[0] for p in palavras), "words": palavras, "bbox": [r.x0, r.y0, r.x1, r.y1],
            "size": ref["size"], "bold": negrito, "italic": italico, "family": fam,
            "font": {"serif": "Times New Roman", "mono": "Courier New"}.get(fam, "Arial"), "color": "#%06x" % ref["color"], "scanned": True,
            "align": "left", "multi": False, "leading": ref["size"] * 1.2, "indent": 0}
