"""Fontes para a edição de texto.

FontePdf: uma fonte que já está no PDF, usada de novo do jeito que está (mesmo desenho das letras).
FonteNova: uma fonte do Windows, embutida só com as letras comuns, para o que a fonte do PDF não tem.
As duas respondem a `codigo(letra)` (bytes para o conteúdo da página) e `largura(letra)` (em 1/1000).
"""
import functools
import glob
import io
import logging
import os
import re

import pymupdf
from fontTools import agl, subset
from fontTools.cffLib import CFFFontSet
from fontTools.ttLib import TTCollection, TTFont

logging.getLogger("fontTools").setLevel(logging.ERROR)  # avisos de data estranha em fontes antigas

_PASTAS = (os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts"),
           os.path.join(os.environ.get("LOCALAPPDATA", ""), r"Microsoft\Windows\Fonts"))
_BASE14 = {"helvetica": "he", "courier": "co", "times": "ti"}
# famílias de texto testadas quando a fonte do PDF não existe no Windows
_CANDIDATAS = ("arial", "timesnewroman", "calibri", "cambria", "verdana", "tahoma", "segoeui", "georgia", "couriernew",
               "trebuchetms", "arialnarrow", "garamond", "bookantiqua", "centurygothic", "consolas", "candara", "corbel",
               "constantia", "franklingothicmedium", "bahnschrift", "microsoftsansserif", "palatinolinotype", "aptos")
_EQUIVALE = {"helvetica": "arial", "helveticaneue": "arial", "liberationsans": "arial", "nimbussanl": "arial", "nimbussans": "arial",
             "arimo": "arial", "times": "timesnewroman", "timesroman": "timesnewroman", "liberationserif": "timesnewroman",
             "nimbusromno9l": "timesnewroman", "tinos": "timesnewroman", "courier": "couriernew", "liberationmono": "couriernew",
             "cousine": "couriernew", "carlito": "calibri", "caladea": "cambria"}
_NEGRITO = ("bold", "black", "heavy", "demi")
_SERIFA = ("times", "serif", "georgia", "garamond", "cambria", "bookman", "minion", "roman", "palatino", "constantia")
# letras que sempre vão numa fonte nova: o Windows-1252 sem os "duplicados" que atrapalham copiar e buscar
_COMUNS = "".join(c for c in bytes(range(32, 256)).decode("cp1252", "ignore") if c not in "\x7f\xa0\xad" and ord(c) not in range(0x80, 0xA0))


def sem_prefixo(nome: str) -> str:
    return re.sub(r"^[A-Z]{6}[+]", "", nome)


def familia(nome: str) -> str:
    """"ABCDEF+Arial-BoldMT" -> "arial"; "Times New Roman,Italic" -> "timesnewroman"."""
    n = re.sub(r"(PS)?MT\b", "", sem_prefixo(nome))
    n = re.sub(r"(?i)(semi|demi|extra)?(bold|black|heavy|regular|medium|italic|oblique|book|roman$|light|regu$|ital$)", "", n)
    n = re.sub(r"[^a-z0-9]", "", n.lower())
    n = n[:-2] if n.endswith("ps") else n
    return _EQUIVALE.get(n, n)


def estilo(nome: str, flags: int = 0) -> tuple[str, bool, bool]:
    """(sans|serif|mono, negrito, itálico) pelo nome e pelas marcas da fonte."""
    n = sem_prefixo(nome).lower()
    if "cour" in n or "mono" in n or "consol" in n or flags & 8:
        tipo = "mono"
    elif any(k in n for k in _SERIFA) and "sans" not in n or (flags & 4 and familia(nome) not in ("arial", "calibri", "verdana", "tahoma", "segoeui")):
        tipo = "serif"
    else:
        tipo = "sans"
    return tipo, bool(flags & 16) or any(k in n for k in _NEGRITO), bool(flags & 2) or "ital" in n or "obli" in n


# ------------------------------------------------------------------ fontes do Windows
@functools.lru_cache(None)
def _instaladas() -> dict:
    """{(família, negrito, itálico): (arquivo, número na coleção, nome para exibir)}"""
    achadas = {}

    def anota(f, arquivo, num):
        nomes = f["name"]
        fam = nomes.getDebugName(1) or ""
        nego, ital = bool(f["head"].macStyle & 1), bool(f["head"].macStyle & 2)
        if not (f["OS/2"].fsType & 0x0002):  # fonte que proíbe ser embutida fica de fora
            achadas.setdefault((re.sub(r"[^a-z0-9]", "", fam.lower()), nego, ital), (arquivo, num, fam))

    for pasta in _PASTAS:
        for arq in glob.glob(os.path.join(pasta, "*.[tToO][tT][fFcC]")):
            try:
                if arq.lower().endswith("ttc"):
                    for i, f in enumerate(TTCollection(arq, lazy=True).fonts):
                        anota(f, arq, i)
                else:
                    with TTFont(arq, lazy=True) as f:
                        anota(f, arq, 0)
            except Exception:  # noqa: BLE001 - arquivo de fonte estragado não pode derrubar a edição
                continue
    return achadas


@functools.lru_cache(64)
def _medidas(arquivo: str, num: int) -> dict:
    """{letra: largura em 1/1000} das letras comuns."""
    with TTFont(arquivo, fontNumber=num, lazy=True) as f:
        cmap, hmtx, upm = f.getBestCmap(), f["hmtx"], f["head"].unitsPerEm
        return {c: hmtx[cmap[ord(c)]][0] * 1000 / upm for c in _COMUNS if ord(c) in cmap}


@functools.lru_cache(256)
def parecida(nome: str, flags: int, larguras: tuple = (), negrito=None, italico=None) -> tuple | None:
    """Fonte do Windows mais próxima: a mesma, se instalada; senão a de larguras mais parecidas."""
    tipo, n, i = estilo(nome, flags)
    n, i = n if negrito is None else negrito, i if italico is None else italico
    inst, fam = _instaladas(), familia(nome)

    def pega(f):
        return inst.get((f, n, i)) or inst.get((f, n, False)) or inst.get((f, False, False))

    if pega(fam):
        return pega(fam)
    melhor = None
    for cand in _CANDIDATAS:
        fonte = inst.get((cand, n, i))
        if not fonte:
            continue
        m = _medidas(fonte[0], fonte[1])
        comuns = [(l, m[c]) for c, l in larguras if c in m and l > 0 and not c.isspace()]
        # larguras iguais = mesmas métricas; o tipo (com/sem serifa, monoespaçada) pesa mais que pequenas diferenças
        nota = sum(abs(a - b) for a, b in comuns) / len(comuns) if comuns else 0
        nota += 0 if estilo(fonte[2])[0] == tipo else 120
        if melhor is None or nota < melhor[0]:
            melhor = (nota, fonte)
    return melhor[1] if melhor else pega({"serif": "timesnewroman", "mono": "couriernew"}.get(tipo, "arial"))


@functools.lru_cache(32)
def _recorte(arquivo: str, num: int, letras: str) -> tuple:
    """Arquivo da fonte só com as letras pedidas + {letra: (glifo, largura)}."""
    f = TTFont(arquivo, fontNumber=num)
    op = subset.Options(layout_features=[], hinting=False, notdef_outline=True, name_IDs=[1, 2, 4, 6], drop_tables=["GSUB", "GPOS", "GDEF", "kern", "DSIG", "meta", "BASE", "JSTF", "MATH"])
    s = subset.Subsetter(op)
    s.populate(unicodes=[ord(c) for c in letras])
    s.subset(f)
    saida = io.BytesIO()
    f.save(saida)
    g = TTFont(io.BytesIO(saida.getvalue()))
    upm, hmtx = g["head"].unitsPerEm, g["hmtx"]
    return saida.getvalue(), {chr(u): (g.getGlyphID(n), hmtx[n][0] * 1000 / upm) for u, n in g.getBestCmap().items()}


class FonteNova:
    """Fonte do Windows embutida no PDF (só com as letras usadas em português + as que o texto pedir)."""

    def __init__(self, arquivo: str, num: int, nome: str, extras: str = ""):
        letras = "".join(sorted(set(_COMUNS) | set(extras)))
        self.dados, self.mapa = _recorte(arquivo, num, letras)
        self.nome = nome
        self.xref = 0

    def tem(self, c: str) -> bool:
        return c in self.mapa

    def codigo(self, c: str) -> bytes:
        return self.mapa[c][0].to_bytes(2, "big")

    def largura(self, c: str) -> float:
        return self.mapa[c][1]

    def preparar(self, page):
        if not self.xref:
            self.xref = page.insert_font(fontname=f"AuN{abs(hash(self.nome)) % 10**8}", fontbuffer=self.dados)
        return self.xref


# ------------------------------------------------------------------ fontes que já estão no PDF
def _hex(t: str) -> str:
    """Texto de um valor do ToUnicode (UTF-16BE)."""
    try:
        return bytes.fromhex(t if len(t) % 4 == 0 else t.zfill(4)).decode("utf-16-be", "ignore")
    except ValueError:
        return ""


def _tounicode(dados: bytes) -> tuple[dict, int]:
    """{código: letra} e o tamanho do código em bytes."""
    t = dados.decode("latin-1")
    mapa, tam = {}, 0
    for bloco in re.findall(r"beginbfchar(.*?)endbfchar", t, re.S):
        for a, b in re.findall(r"<\s*([0-9A-Fa-f]+)\s*>\s*<\s*([0-9A-Fa-f ]*)\s*>", bloco):
            mapa[int(a, 16)], tam = _hex(b.replace(" ", "")), max(tam, len(a) // 2)
    for bloco in re.findall(r"beginbfrange(.*?)endbfrange", t, re.S):
        for a, b, lista, ini in re.findall(r"<\s*([0-9A-Fa-f]+)\s*>\s*<\s*([0-9A-Fa-f]+)\s*>\s*(?:\[(.*?)\]|<\s*([0-9A-Fa-f]+)\s*>)", bloco, re.S):
            i0, i1, tam = int(a, 16), min(int(b, 16), int(a, 16) + 65535), max(tam, len(a) // 2)
            if lista:
                for k, v in enumerate(re.findall(r"<\s*([0-9A-Fa-f]+)\s*>", lista)):
                    mapa[i0 + k] = _hex(v)
            elif len(ini) <= 4:
                base = int(ini, 16)
                for k in range(i1 - i0 + 1):
                    if base + k < 0x10000 and not 0xD800 <= base + k < 0xE000:
                        mapa[i0 + k] = chr(base + k)
            else:
                ult = _hex(ini)
                for k in range(i1 - i0 + 1):
                    if ult and ord(ult[-1]) + k < 0xD800:
                        mapa[i0 + k] = ult[:-1] + chr(ord(ult[-1]) + k)
    return mapa, tam


class FontePdf:
    """Fonte existente no PDF. `ok` = dá para escrever com ela."""

    def __init__(self, doc, xref: int):
        self.doc, self.xref, self.ok = doc, xref, False
        self.mapa: dict[str, int] = {}
        self.larg: dict[int, float] = {}
        self.padrao = 0.0
        self.bytes = 1
        try:
            self._ler()
        except Exception:  # noqa: BLE001 - fonte fora do padrão: usa uma parecida do Windows
            self.ok = False

    # ----- leitura dos objetos do PDF
    def _chave(self, xref, chave):
        """Valor de uma chave; referências são resolvidas para o texto do objeto."""
        tipo, v = self.doc.xref_get_key(xref, chave)
        if tipo == "xref":
            n = int(v.split()[0])
            return "xref", n, self.doc.xref_object(n, compressed=True)
        return tipo, 0, v

    def _ler(self):
        sub = self.doc.xref_get_key(self.xref, "Subtype")[1]
        self.tipo = sub
        if sub == "/Type3":
            return
        tu = self.doc.xref_get_key(self.xref, "ToUnicode")
        uni, _ = _tounicode(self.doc.xref_stream(int(tu[1].split()[0]))) if tu[0] == "xref" else ({}, 0)
        if sub == "/Type0":
            self._ler_type0(uni)
        else:
            self._ler_simples(uni)
        self.ok = bool(self.mapa)

    def _arquivo(self):
        """Verificador "este glifo existe e tem desenho?" do arquivo embutido; None = fonte não embutida."""
        _, ext, _, dados = self.doc.extract_font(self.xref)[:4]
        if not dados:
            return None, None
        if ext in ("ttf", "otf") and dados[:4] in (b"\x00\x01\x00\x00", b"true", b"OTTO"):
            f = TTFont(io.BytesIO(dados), lazy=True)
            if "glyf" in f:
                # direto na tabela de posições: glifo vazio começa onde termina (não depende do resto do arquivo estar certo)
                loca = f.reader["loca"]
                t = 4 if f["head"].indexToLocFormat else 2
                return (lambda g: 0 < g < len(loca) // t - 1 and loca[g * t:g * t + t] != loca[g * t + t:g * t + 2 * t]), f
            dados = f.reader["CFF "]
        if ext in ("cff", "otf", "cid"):
            cff = CFFFontSet()
            cff.decompile(io.BytesIO(dados), None)
            topo = cff[0]
            return topo, None
        return False, None

    def _ler_type0(self, uni):
        if self.doc.xref_get_key(self.xref, "Encoding")[1] != "/Identity-H" or not uni:
            return
        self.bytes = 2
        mu = pymupdf.mupdf
        obj = mu.pdf_new_indirect(pymupdf._as_pdf_document(self.doc), self.xref, 0)
        desc = mu.pdf_array_get(mu.pdf_dict_gets(obj, "DescendantFonts"), 0)
        dw = mu.pdf_dict_gets(desc, "DW")
        self.padrao = mu.pdf_to_real(dw) if mu.pdf_is_number(dw) else 1000.0
        self._ler_w(mu.pdf_dict_gets(desc, "W"))
        c2g = mu.pdf_dict_gets(desc, "CIDToGIDMap")
        tabela = self.doc.xref_stream(mu.pdf_to_num(c2g)) if mu.pdf_is_stream(c2g) else None
        ver, _ = self._arquivo()
        if ver is None or ver is False:
            return
        if callable(ver):
            def existe(cid):
                g = int.from_bytes(tabela[cid * 2:cid * 2 + 2], "big") if tabela else cid
                return ver(g)
        else:
            nomes = set(ver.charset)
            cid_font = hasattr(ver, "ROS")

            def existe(cid):
                nome = f"cid{cid:05d}" if cid_font else (ver.charset[cid] if cid < len(ver.charset) else "")
                return cid > 0 and nome in nomes
        for cod, letra in uni.items():
            if len(letra) == 1 and letra not in self.mapa and (letra == " " or (not letra.isspace() and existe(cod))):
                self.mapa[letra] = cod

    def _ler_w(self, w):
        # [ c [w1 w2 ...]  c1 c2 w ... ]
        mu = pymupdf.mupdf
        n, i = mu.pdf_array_len(w), 0
        while i < n - 1:
            c, prox = mu.pdf_to_int(mu.pdf_array_get(w, i)), mu.pdf_array_get(w, i + 1)
            if mu.pdf_is_array(prox):
                for k in range(mu.pdf_array_len(prox)):
                    self.larg[c + k] = mu.pdf_to_real(mu.pdf_array_get(prox, k))
                i += 2
            else:
                v = mu.pdf_to_real(mu.pdf_array_get(w, i + 2))
                for k in range(c, min(mu.pdf_to_int(prox), 65535) + 1):
                    self.larg[k] = v
                i += 3

    def _ler_simples(self, uni):
        base_nome = sem_prefixo(self.doc.xref_get_key(self.xref, "BaseFont")[1].lstrip("/"))
        tipo, _, enc = self._chave(self.xref, "Encoding")
        ver, ttf = self._arquivo()
        if ver is False:
            # Type 1 antigo: só confia nas letras que o próprio PDF descreve
            ver = None
            embutida = True
        else:
            embutida = ver is not None
        mapa = {}
        codec = {"/WinAnsiEncoding": "cp1252", "/MacRomanEncoding": "mac_roman"}
        nome_base = next((k for k in codec if k in enc), None) if tipo != "null" else None
        if nome_base is None and not embutida:
            nome_base = "/WinAnsiEncoding" if tipo != "null" else None
        if nome_base:
            for cod in range(32, 256):
                try:
                    mapa[cod] = bytes([cod]).decode(codec[nome_base])
                except UnicodeDecodeError:
                    pass
        elif not embutida:
            mapa = {c: chr(c) for c in range(32, 127)}  # StandardEncoding: só o ASCII é garantido
        dif = re.search(r"/Differences\s*\[(.*?)\]", enc, re.S) if tipo != "null" else None
        if dif:
            cod = 0
            for t in re.findall(r"/[^\s/\]]+|\d+", dif.group(1)):
                if t[0] == "/":
                    u = agl.toUnicode(t[1:])
                    mapa.pop(cod, None)
                    if u:
                        mapa[cod] = u
                    cod += 1
                else:
                    cod = int(t)
        if uni:
            # com ToUnicode, só entra o que ele conhece (senão copiar/buscar sairia errado)
            mapa = {c: u for c, u in uni.items() if c < 256}
        pri = self.doc.xref_get_key(self.xref, "FirstChar")
        ini = int(pri[1]) if pri[0] == "int" else 0
        ws = self._chave(self.xref, "Widths")
        if ws[0] != "null":
            nums = re.findall(r"-?\d*\.?\d+", re.sub(r"(\d+) 0 R", lambda m: self.doc.xref_object(int(m.group(1))), ws[2]))
            self.larg = {ini + k: float(v) for k, v in enumerate(nums)}
        elif not embutida:
            fam = next((v for k, v in _BASE14.items() if base_nome.lower().startswith(k)), None)
            if not fam:
                return
            _, n, i = estilo(base_nome)
            suf = {(0, 0): {"he": "lv", "co": "ur", "ti": "ro"}[fam], (1, 0): "bo", (0, 1): "it", (1, 1): "bi"}[(int(n), int(i))]
            f = pymupdf.Font(fam + suf)
            self.larg = {c: f.glyph_advance(ord(u)) * 1000 for c, u in mapa.items() if len(u) == 1}
        glifos = None
        if ttf is not None:
            glifos = self._codigos_com_desenho(ttf, ver)
        elif embutida and ver is not None:
            nomes = {agl.toUnicode(n) for n in ver.charset}
            glifos = {c for c, u in mapa.items() if u in nomes} if len(nomes & set(mapa.values())) > 1 else None
        for cod, letra in mapa.items():
            if len(letra) != 1 or letra in self.mapa or letra in "\xa0\xad" or (letra != " " and letra.isspace()):
                continue
            if self.larg.get(cod, 0) <= 0:
                continue  # fora do que o PDF embutiu
            if letra != " " and glifos is not None and cod not in glifos:
                continue
            self.mapa[letra] = cod

    @staticmethod
    def _codigos_com_desenho(ttf, ver) -> set | None:
        """Códigos de 1 byte que levam a um glifo com desenho, pelas tabelas cmap do TrueType."""
        try:
            tabelas = ttf["cmap"].tables if "cmap" in ttf else []
            pares = [(t, u, ttf.getGlyphID(nome)) for t in tabelas for u, nome in t.cmap.items()]
        except Exception:  # noqa: BLE001 - tabela estragada: fica sem essa conferência
            return None
        out = set()
        for t, u, g in pares:
            if not ver(g):
                continue
            if t.platformID == 3 and t.platEncID == 1:
                try:
                    out.add(chr(u).encode("cp1252")[0])
                except UnicodeEncodeError:
                    pass
            else:
                out.add(u & 255)
        return out or None

    # ----- uso
    def tem(self, c: str) -> bool:
        return self.ok and c in self.mapa

    def codigo(self, c: str) -> bytes:
        return self.mapa[c].to_bytes(self.bytes, "big")

    def largura(self, c: str) -> float:
        return self.larg.get(self.mapa[c], self.padrao)

    def larguras(self) -> tuple:
        return tuple((c, round(self.largura(c))) for c in sorted(self.mapa) if c in _COMUNS)

    def preparar(self, _page):
        return self.xref


__all__ = ["FonteNova", "FontePdf", "estilo", "familia", "parecida", "sem_prefixo"]
