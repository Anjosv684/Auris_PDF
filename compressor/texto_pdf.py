"""Leitura e reescrita do texto original de uma página.

Um Bloco é o que o usuário edita de uma vez: um parágrafo inteiro, uma célula de tabela ou uma linha solta.
Reescrever = apagar só as letras do bloco e desenhar o texto novo com a fonte do próprio PDF. Cada letra que
continua mantém o estilo que tinha (negrito, cor, tamanho); letra nova herda o estilo da vizinha.

Coordenadas: (u, v) é o sistema da linha — u na direção da escrita, v para baixo — para que texto
deitado funcione igual ao normal.
"""
import difflib
import statistics
import unicodedata
from dataclasses import dataclass, field

import pymupdf

from fontes import FonteNova, FontePdf, estilo, familia, parecida, sem_prefixo

pymupdf.TOOLS.set_subset_fontnames(True)  # "ABCDEF+Arial": distingue duas Arial recortadas no mesmo PDF

_LIXO = 0.3  # fração de letras ilegíveis a partir da qual o texto do PDF não serve para editar


@dataclass(eq=False)
class Letra:
    c: str
    u: float          # início
    v: float          # linha de base
    av: float         # avanço observado até a próxima letra
    fonte: str
    flags: int
    tam: float
    cor: int
    alfa: int = 255
    traco: bool = False  # contorno além do preenchimento (negrito falso)
    bbox: tuple = ()
    lb: float = 0        # largura do próprio desenho (sem espaço extra entre letras)
    lig: bool = False    # divide um desenho só com a vizinha ("fi", "ti")
    real: bool = True    # espaço que existe no PDF (e não deduzido do vão)
    copias: tuple = ()   # deslocamentos das cópias da mesma letra por cima (negrito falso)


@dataclass(eq=False)
class Linha:
    letras: list
    dir: tuple
    u0: float = 0
    u1: float = 0
    v: float = 0
    tam: float = 0
    cima: float = 0
    baixo: float = 0

    def __post_init__(self):
        vis = [l for l in self.letras if not l.c.isspace()]
        self.u0, self.u1 = vis[0].u, max(l.u + l.av for l in vis)
        self.v = statistics.median(l.v for l in vis)
        self.tam = statistics.median(l.tam for l in vis)
        self.cima, self.baixo = self.v - self.tam * 0.78, self.v + self.tam * 0.22

    @property
    def texto(self):
        return "".join(l.c for l in self.letras)


@dataclass(eq=False)
class Bloco:
    linhas: list
    alinha: str = "esq"   # esq | dir | centro | just
    livre_dir: float = 0  # até onde o texto pode ir sem encostar em nada
    livre_esq: float = 0
    livre_baixo: float = 0
    extras: dict = field(default_factory=dict)

    @property
    def dir(self):
        return self.linhas[0].dir

    @property
    def u0(self):
        return min(l.u0 for l in self.linhas)

    @property
    def u1(self):
        return max(l.u1 for l in self.linhas)

    @property
    def entrelinha(self):
        vs = [b.v - a.v for a, b in zip(self.linhas, self.linhas[1:])]
        return statistics.median(vs) if vs else self.linhas[0].tam * 1.2

    def sequencia(self) -> list:
        """Letras do bloco em ordem; a quebra automática entre linhas vira um espaço."""
        out = []
        for i, ln in enumerate(self.linhas):
            if i and not out[-1].c.isspace() and not (out[-1].c == "-" and ln.letras[0].c.islower()):
                a = out[-1]
                out.append(Letra(" ", a.u + a.av, a.v, 0, a.fonte, a.flags, a.tam, a.cor, a.alfa, a.traco))
            out.extend(ln.letras)
        return out

    @property
    def texto(self):
        return "".join(l.c for l in self.sequencia())


# ------------------------------------------------------------------ geometria da linha
def _uv(p, d):
    return p[0] * d[0] + p[1] * d[1], -p[0] * d[1] + p[1] * d[0]


def _xy(u, v, d):
    return u * d[0] - v * d[1], u * d[1] + v * d[0]


def _caixa_uv(r, d):
    us, vs = zip(*(_uv(p, d) for p in ((r[0], r[1]), (r[2], r[1]), (r[0], r[3]), (r[2], r[3]))))
    return min(us), min(vs), max(us), max(vs)


def caixa(bloco: Bloco) -> pymupdf.Rect:
    d = bloco.dir
    v0, v1 = bloco.linhas[0].cima - bloco.linhas[0].tam * 0.1, bloco.linhas[-1].baixo
    ps = [_xy(u, v, d) for u in (bloco.u0, bloco.u1) for v in (v0, v1)]
    return pymupdf.Rect(min(p[0] for p in ps), min(p[1] for p in ps), max(p[0] for p in ps), max(p[1] for p in ps))


# ------------------------------------------------------------------ leitura
def _limpa(c: str) -> str:
    return " " if c in "\xa0    \t" else c


def ilegivel(c: str) -> bool:
    o = ord(c)
    return o == 0xFFFD or 0xE000 <= o < 0xF900 or (o < 32 and c not in "\t\n\r")


def ler_linhas(page) -> list[Linha]:
    """Linhas de texto visíveis, já separadas em colunas/células."""
    out = []
    vistas: dict = {}

    def repetida(x: Letra, d) -> bool:
        """A mesma letra já foi desenhada aqui: guarda como cópia em vez de virar outro texto."""
        raio = max(0.35, x.tam * 0.06)
        a, b = int(x.u // 2), int(x.v // 2)
        for i in (a - 1, a, a + 1):
            for j in (b - 1, b, b + 1):
                for y in vistas.get((x.c, d, i, j), ()):
                    if abs(y.u - x.u) < raio and abs(y.v - x.v) < raio and abs(y.tam - x.tam) < 0.2:
                        y.copias += ((x.u - y.u, x.v - y.v, x.cor),)
                        return True
        vistas.setdefault((x.c, d, a, b), []).append(x)
        return False

    flags = pymupdf.TEXTFLAGS_RAWDICT & ~pymupdf.TEXT_PRESERVE_IMAGES & ~pymupdf.TEXT_PRESERVE_LIGATURES
    for b in page.get_text("rawdict", flags=flags)["blocks"]:
        for l in b.get("lines", []):
            if l.get("wmode"):
                continue
            d = tuple(l["dir"])
            ls = []
            for s in l["spans"]:
                if s.get("alpha", 255) == 0:
                    continue
                cf = s.get("char_flags", 16)
                inicio = len(ls)
                for ch in s["chars"]:
                    u, v = _uv(ch["origin"], d)
                    bx = _caixa_uv(ch["bbox"], d)
                    ls.append(Letra(_limpa(ch["c"]), u, v, max(0.0, bx[2] - u), s["font"], s["flags"], s["size"], s["color"],
                                    s.get("alpha", 255), bool(cf & 32) and bool(cf & 16), tuple(ch["bbox"]), bx[2] - bx[0], real=not ch.get("synthetic")))
                _separa_ligaduras(ls, inicio)
            ls = [x for x in ls if x.c.isspace() or not repetida(x, d)]
            ls.sort(key=lambda x: x.u)
            out.extend(Linha(g, d) for g in _colunas(ls))
    out.sort(key=lambda x: (x.dir, round(x.v, 1), x.u0))
    return out


def _separa_ligaduras(ls: list, inicio: int):
    """"fi" desenhado num glifo só chega como "f" com a largura toda e "i" com largura zero: divide por igual."""
    i = inicio
    while i < len(ls):
        j = i + 1
        while j < len(ls) and ls[j].lb < 0.01 < ls[i].lb and not ls[j].c.isspace() and not ls[i].c.isspace() and not unicodedata.combining(ls[j].c):
            j += 1
        if j - i > 1:
            parte = ls[i].lb / (j - i)
            for k, x in enumerate(ls[i:j]):
                x.u, x.lb, x.av, x.lig = ls[i].u + parte * k, parte, parte, True
        i = j


def _colunas(ls: list) -> list[list]:
    """Corta a linha onde há um vão grande (colunas, "Nome: ...      Data: ...") e tira espaços das pontas."""
    # linha justificada pode ter espaços enormes, mas todos parecidos e feitos com espaço de verdade: não é tabela
    vis = [l for l in ls if not l.c.isspace()]
    vaos = [b.u - a.u - a.av for a, b in zip(vis, vis[1:]) if b.u - a.u - a.av > b.tam * 0.16]
    reais = sum(l.c.isspace() and l.real for l in ls)
    corte = max((l.tam for l in vis), default=0) * 1.3
    if len(vaos) >= 3 and reais >= len(vaos) and max(vaos) < statistics.median(vaos) * 1.6:
        corte = max(vaos) + 1
    grupos, atual, ult = [], [], None
    for l in ls:
        if l.c.isspace():
            if atual:
                atual.append(l)
            continue
        if ult is not None and l.u - (ult.u + ult.av) > corte:
            grupos.append(atual)
            atual = []
        elif ult is not None and not atual[-1].c.isspace() and l.u - (ult.u + ult.av) > l.tam * 0.16:
            atual.append(Letra(" ", ult.u + ult.av, ult.v, 0, ult.fonte, ult.flags, ult.tam, ult.cor, ult.alfa, ult.traco))
        atual.append(l)
        ult = l
    if atual:
        grupos.append(atual)
    out = []
    for g in grupos:
        while g and g[-1].c.isspace():
            g.pop()
        if not g:
            continue
        # vários espaços seguidos (recuo feito na barra de espaço) contam como um só, com o vão real
        limpo = []
        for l in g:
            if l.c.isspace() and limpo and limpo[-1].c.isspace():
                continue
            limpo.append(l)
        for a, b in zip(limpo, limpo[1:]):
            a.av = max(0.0, b.u - a.u)
        out.append(limpo)
    return out


def _fios(page) -> list:
    """Traços, bordas de tabela e imagens: [(retângulo, é_imagem)]. Fundos grandes não contam como obstáculo."""
    area = abs(page.rect)
    out = []
    for g in page.get_drawings():
        for it in g["items"]:
            if it[0] == "l":
                r = pymupdf.Rect(it[1], it[2]).normalize()
                if r.width < 1.5 or r.height < 1.5:
                    out.append(tuple(r))
            elif it[0] in ("re", "qu"):
                r = pymupdf.Rect(it[1]) if it[0] == "re" else it[1].rect
                r.normalize()
                if r.width < 3 or r.height < 3:
                    out.append(tuple(r))
                elif abs(r) < area * 0.9:
                    # borda da caixa: quatro lados
                    out += [(r.x0, r.y0, r.x0, r.y1), (r.x1, r.y0, r.x1, r.y1), (r.x0, r.y0, r.x1, r.y0), (r.x0, r.y1, r.x1, r.y1)]
    for im in page.get_image_info():
        r = pymupdf.Rect(im["bbox"]) & page.cropbox
        if not r.is_empty and abs(r) < area * 0.35:
            out.append(tuple(r))
    return out


def ler_blocos(page) -> list[Bloco]:
    linhas = ler_linhas(page)
    fios = _fios(page)
    blocos = []
    usadas = set()
    for i, ln in enumerate(linhas):
        if i in usadas:
            continue
        grupo = [ln]
        usadas.add(i)
        while True:
            j = _continua(grupo, linhas, usadas, fios)
            if j is None:
                break
            usadas.add(j)
            grupo.append(linhas[j])
        # só é parágrafo se as linhas de cima estavam cheias (senão são linhas independentes: endereço, lista, tabela)
        for parte in _quebra_natural(grupo):
            blocos.append(Bloco(parte))
    for b in blocos:
        b.alinha = _alinhamento(b, blocos)
        limites(b, linhas, fios, page)
    return blocos


def _continua(grupo, linhas, usadas, fios):
    a = grupo[-1]
    for j, b in enumerate(linhas):
        if j in usadas or b.dir != a.dir or not 0 < b.v - a.v <= a.tam * 2.1 or abs(b.tam - a.tam) > 0.4:
            continue
        if familia(b.letras[0].fonte) != familia(a.letras[-1].fonte) and familia(b.letras[-1].fonte) != familia(a.letras[0].fonte):
            continue
        if len(grupo) >= 2:
            if abs(b.u0 - a.u0) > 1.5 or abs((b.v - a.v) - (a.v - grupo[-2].v)) > a.tam * 0.12:
                continue
        elif not -1.5 <= a.u0 - b.u0 <= a.tam * 7:  # recuo na primeira linha
            continue
        # outra linha no meio, ou um fio separando (linha de tabela)
        if any(k not in (j,) and c is not a and c.dir == a.dir and a.v + 0.5 < c.v < b.v - 0.5 and c.u0 < a.u1 and c.u1 > a.u0 for k, c in enumerate(linhas)):
            continue
        if _fio_entre(a, b, fios):
            continue
        # tem outra coisa na mesma altura, dentro da largura do parágrafo: é tabela ou formulário
        if any(c is not b and c.dir == a.dir and abs(c.v - b.v) < 1 and b.u1 <= c.u0 < max(l.u1 for l in grupo) for c in linhas):
            continue
        return j
    return None


def _fio_entre(a, b, fios) -> bool:
    for f in fios:
        u0, v0, u1, v1 = _caixa_uv(f, a.dir)
        if v1 - v0 < 3 and u1 - u0 > a.tam * 2 and a.v + a.tam * 0.25 < v0 < b.v - b.tam * 0.6 and u0 < min(a.u1, b.u1) and u1 > max(a.u0, b.u0):
            # sublinhado (colado no texto e da largura dele) não separa
            return True
    return False


def _quebra_natural(grupo: list) -> list[list]:
    if len(grupo) == 1:
        return [grupo]
    direita = max(l.u1 for l in grupo)
    partes = [[grupo[0]]]
    for a, b in zip(grupo, grupo[1:]):
        fim = next((i for i, l in enumerate(b.letras) if l.c.isspace()), len(b.letras))
        palavra = sum(l.av for l in b.letras[:fim])
        cheia = a.u1 + a.tam * 0.2 + palavra > direita - a.tam * 0.6
        if cheia and a.u1 - a.u0 > a.tam * 6:
            partes[-1].append(b)
        else:
            partes.append([b])
    return partes


def _alinhamento(b: Bloco, todos: list) -> str:
    if len(b.linhas) > 1:
        corpo = b.linhas[:-1]
        if len(corpo) >= 2 and all(abs(l.u1 - b.u1) < 1.2 for l in corpo):
            return "just"
        if len(corpo) == 1 and abs(b.linhas[0].u0 - b.linhas[1].u0) < 1:
            vaos = [l.av for l in corpo[0].letras if l.c.isspace()]
            ult = [l.av for l in b.linhas[-1].letras if l.c.isspace()]
            if vaos and ult and statistics.median(vaos) > statistics.median(ult) * 1.25:
                return "just"
        return "esq"
    # linha solta: olha as outras linhas da mesma coluna e vê qual lado elas têm em comum
    l = b.linhas[0]
    esq = dir_ = cen = 0
    for o in todos:
        if o is b or o.dir != b.dir:
            continue
        for m in o.linhas:
            if abs(m.v - l.v) > 200 or m.u1 < l.u0 or m.u0 > l.u1 or abs((m.u1 - m.u0) - (l.u1 - l.u0)) < 1.5:
                continue
            e, r, c = abs(m.u0 - l.u0) < 0.8, abs(m.u1 - l.u1) < 0.8, abs(m.u0 + m.u1 - l.u0 - l.u1) < 1.2
            esq, dir_, cen = esq + e, dir_ + (r and not e), cen + (c and not e and not r)
    if esq:
        return "esq"
    # encostada na margem direita do texto, na metade direita da folha (data, número de página, rodapé)
    if not dir_ and not cen:
        mesmas = [m for o in todos for m in o.linhas if m.dir == b.dir]
        a, z = min(m.u0 for m in mesmas), max(m.u1 for m in mesmas)
        if len(mesmas) > 3 and abs(l.u1 - z) < 1.5 and l.u0 > (a + z) / 2:
            return "dir"
    if dir_ >= 1 and dir_ >= cen:
        return "dir"
    return "centro" if cen >= 1 else "esq"


def limites(b: Bloco, linhas: list, fios: list, page, mover=(0.0, 0.0)):
    """Espaço livre em volta do bloco (no lugar de destino): à direita, à esquerda e embaixo."""
    d = b.dir
    proprias = {id(l) for l in b.linhas}
    du, dv = _uv(mover, d)
    u0, u1 = b.u0 + du, b.u1 + du
    topo, fundo = b.linhas[0].cima + dv, b.linhas[-1].baixo + dv
    tam = b.linhas[0].tam
    folga = tam * 0.35
    pg = _caixa_uv(page.rect * page.derotation_matrix if page.rotation else page.rect, d)
    margem = min(max(10.0, min((l.u0 for l in linhas if l.dir == d), default=20) - pg[0]), 40.0)
    direita, esquerda, baixo = pg[2] - margem, pg[0] + margem, pg[3] - 14
    caixas = [(l.u0, l.cima, l.u1, l.baixo, True) for l in linhas if id(l) not in proprias and l.dir == d]
    caixas += [(*_caixa_uv(caixa(Bloco([l])), d), True) for l in linhas if l.dir != d]
    caixas += [(*_caixa_uv(f, d), False) for f in fios]
    for x0, y0, x1, y1, _ in caixas:
        if y1 > topo + tam * 0.15 and y0 < fundo - tam * 0.15 and not (x1 - x0 > 5 and y1 - y0 < 3):
            if x0 >= u1 - 1.0:
                direita = min(direita, x0 - folga * (0.4 if x1 - x0 < 3 else 1))
            if x1 <= u0 + 1.0:
                esquerda = max(esquerda, x1 + folga * (0.4 if x1 - x0 < 3 else 1))
    direita, esquerda = max(direita, u1), min(esquerda, u0)
    larg1 = direita if len(b.linhas) == 1 else u1
    for x0, y0, x1, y1, _ in caixas:
        if x1 > u0 + 1 and x0 < larg1 - 1 and y0 >= fundo - tam * 0.3 and not (x1 - x0 < 3 and y1 - y0 > 5):
            if y1 - y0 < 2.5 and y0 < fundo + tam * 0.12 and x1 - x0 < (u1 - u0) * 1.1 + 4:
                continue  # sublinhado do próprio texto
            baixo = min(baixo, y0 - tam * 0.05)
    b.livre_dir, b.livre_esq, b.livre_baixo = direita, esquerda, max(baixo, fundo)


# ------------------------------------------------------------------ fontes do bloco
class Fontes:
    """Escolhe com que fonte desenhar cada letra: a do PDF; se ela não tiver a letra, a do Windows mais próxima."""

    def __init__(self, page, letras=()):
        self.letras = letras
        self.page, self.doc = page, page.parent
        self.xrefs = [(f[0], f[3]) for f in page.get_fonts(full=True)]
        self.lidas: dict[int, FontePdf] = {}
        self.novas: dict = {}
        self.nomes: dict[tuple, list[FontePdf]] = {}
        self.texto = ""

    def _ler(self, x) -> FontePdf:
        if x not in self.lidas:
            self.lidas[x] = FontePdf(self.doc, x)
        return self.lidas[x]

    def do_pdf(self, nome: str, flags: int) -> list[FontePdf]:
        chave = (nome, flags & 18)
        if chave not in self.nomes:
            achadas = [x for x, n in self.xrefs if n == nome]
            if not achadas:
                # o MuPDF corta nomes longos e às vezes usa o nome interno do arquivo: confirma pelo estilo e pelas larguras
                def simples(n):
                    return "".join(c for c in sem_prefixo(n).lower() if c.isalnum()).replace("book", "").replace("regular", "")
                k, est = simples(nome), estilo(nome, flags)[1:]
                amostra = [l for l in self.letras if l.fonte == nome and l.flags & 18 == flags & 18]
                cands = [(x, n) for x, n in self.xrefs if k and (simples(n).startswith(k) or k.startswith(simples(n)))]
                cands = [(x, n) for x, n in cands if self._confere(self._ler(x), amostra)]
                achadas = [x for x, n in cands if estilo(n)[1:] == est] or [x for x, _ in cands]
            self.nomes[chave] = [f for f in map(self._ler, achadas) if f.ok]
        return self.nomes[chave]

    @staticmethod
    def _confere(f: FontePdf, amostra: list) -> bool:
        difs = [abs(f.largura(l.c) * l.tam / 1000 - l.lb) for l in amostra if l.bbox and not l.lig and f.tem(l.c) and not l.c.isspace()]
        return bool(difs) and statistics.median(difs) < 0.3

    def nova(self, nome: str, flags: int, negrito=None, italico=None, base: FontePdf | None = None):
        k = (nome, flags & 30, negrito, italico)
        if k not in self.novas:
            arq = parecida(nome, flags, base.larguras() if base else (), negrito, italico)
            self.novas[k] = FonteNova(*arq, extras="".join(sorted({c for c in self.texto if ord(c) > 255}))) if arq else None
        return self.novas[k]

    def para(self, c: str, l: Letra, muda: dict):
        """(fonte, letra que será desenhada)"""
        nome = muda.get("font") or l.fonte
        trocou = bool(muda.get("font")) or muda.get("bold") is not None or muda.get("italic") is not None
        originais = self.do_pdf(l.fonte, l.flags)
        if trocou:
            _, n, i = estilo(l.fonte, l.flags)
            n = n if muda.get("bold") is None else bool(muda["bold"])
            i = i if muda.get("italic") is None else bool(muda["italic"])
            if not muda.get("font"):
                # a mesma família com outro estilo pode já estar no PDF
                for x, nm in self.xrefs:
                    if familia(nm) == familia(l.fonte) and estilo(nm)[1:] == (n, i):
                        f = self._ler(x)
                        if f.tem(c):
                            return f, c
            f = self.nova(nome, 0 if muda.get("font") else l.flags & 12, n, i, originais[0] if originais else None)
        else:
            for f in originais:
                if f.tem(c):
                    return f, c
            f = self.nova(nome, l.flags, base=originais[0] if originais else None)
        if f is not None and f.tem(c):
            return f, c
        # símbolo que a fonte escolhida não tem
        for reserva in ("Segoe UI", "Segoe UI Symbol", "Arial"):
            g = self.nova(reserva, 0)
            if g is not None and g.tem(c):
                return g, c
        return (f, "?") if f is not None else (None, c)


# ------------------------------------------------------------------ apagar
def apagar(page, letras: list, d: tuple):
    """Remove exatamente estas letras: uma faixa fina no meio de cada uma, que não alcança as linhas vizinhas."""
    marcou = False
    trechos, atual = [], None
    for l in letras:
        if not l.bbox or l.lb <= 0:
            continue
        x0, x1 = l.u, l.u + l.lb
        f = min((x1 - x0) * 0.2, 1.0)
        faixa = [x0 + f, l.v - l.tam * 0.32, x1 - f, l.v - l.tam * 0.24]
        if atual and abs(atual[1] - faixa[1]) < 0.01 and 0 <= faixa[0] - atual[2] < l.tam * 0.6:
            atual[2] = faixa[2]
        else:
            atual = faixa
            trechos.append(atual)
    for a, b, c, e in trechos:
        ps = [_xy(u, v, d) for u in (a, c) for v in (b, e)]
        r = pymupdf.Rect(min(p[0] for p in ps), min(p[1] for p in ps), max(p[0] for p in ps), max(p[1] for p in ps))
        page.add_redact_annot(r, fill=False)
        marcou = True
    if marcou:
        page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE, graphics=pymupdf.PDF_REDACT_LINE_ART_NONE, text=pymupdf.PDF_REDACT_TEXT_REMOVE)


# ------------------------------------------------------------------ desenhar
def _num(x: float) -> str:
    return f"{x:.4f}".rstrip("0").rstrip(".") or "0"


def _recursos(page, tipo: str):
    """Dicionário de recursos da página (Font, ExtGState), criado se não existir."""
    mu = pymupdf.mupdf
    pdf = pymupdf._as_pdf_document(page.parent)
    pag = mu.pdf_lookup_page_obj(pdf, page.number)
    res = mu.pdf_dict_get_inheritable(pag, pymupdf.PDF_NAME("Resources"))
    if not mu.pdf_is_dict(res):
        res = mu.pdf_new_dict(pdf, 2)
        mu.pdf_dict_puts(pag, "Resources", res)
    d = mu.pdf_dict_gets(res, tipo)
    if not mu.pdf_is_dict(d):
        d = mu.pdf_new_dict(pdf, 2)
        mu.pdf_dict_puts(res, tipo, d)
    return pdf, d


def _recurso(page, xref: int) -> str:
    pdf, fontes = _recursos(page, "Font")
    nome = f"AuF{xref}"
    pymupdf.mupdf.pdf_dict_puts(fontes, nome, pymupdf.mupdf.pdf_new_indirect(pdf, xref, 0))
    return nome


def _opacidade(page, alfa: int) -> str:
    mu = pymupdf.mupdf
    pdf, gs = _recursos(page, "ExtGState")
    nome = f"AuG{alfa}"
    if not mu.pdf_is_dict(mu.pdf_dict_gets(gs, nome)):
        g = mu.pdf_new_dict(pdf, 2)
        for k in ("ca", "CA"):
            mu.pdf_dict_puts(g, k, mu.pdf_new_real(alfa / 255))
        mu.pdf_dict_puts(gs, nome, g)
    return nome


def desenhar(page, itens: list, d: tuple):
    """itens: [(fonte, letra, u, v, tamanho, cor 0xRRGGBB, escala horizontal, contorno, opacidade)]"""
    if not itens:
        return
    # cópias sobrepostas do original (negrito falso, sombra): vão antes, por baixo
    atras: dict = {}
    for it in itens:
        for k, (du, dv, cor) in enumerate(it[9] if len(it) > 9 else ()):
            atras.setdefault(k, []).append((*it[:2], it[2] + du, it[3] + dv, it[4], cor if it[10] else it[5], *it[6:9]))
    itens = [x for k in sorted(atras) for x in atras[k]] + [it[:9] for it in itens]
    inv = ~page.transformation_matrix
    cmds = ["q"]
    i = 0
    while i < len(itens):
        f, _, u, v, tam, cor, esc, traco, alfa = itens[i]
        j, pena, corrida = i, u, []
        while j < len(itens) and itens[j][0] is f and itens[j][3:9] == (v, tam, cor, esc, traco, alfa):
            dif = itens[j][2] - pena
            if abs(dif) > 0.01:
                corrida.append(_num(-dif * 1000 / (tam * esc)))
                pena = itens[j][2]
            corrida.append(f.codigo(itens[j][1]))
            pena += f.largura(itens[j][1]) * tam * esc / 1000
            j += 1
        tj, buf = [], b""
        for c in corrida:
            if isinstance(c, bytes):
                buf += c
            else:
                if buf:
                    tj.append(f"<{buf.hex()}>")
                    buf = b""
                tj.append(c)
        tj.append(f"<{buf.hex()}>")
        nome = _recurso(page, f.preparar(page))
        o = pymupdf.Point(*_xy(u, v, d)) * inv
        h = pymupdf.Point(*_xy(u + 1, v, d)) * inv - o    # direção da escrita em coordenadas do PDF
        c = pymupdf.Point(*_xy(u, v - 1, d)) * inv - o    # para cima
        r, g, b = (cor >> 16 & 255) / 255, (cor >> 8 & 255) / 255, (cor & 255) / 255
        rgb = f"{_num(r)} {_num(g)} {_num(b)}"
        cmds.append(f"/{_opacidade(page, alfa)} gs")
        cmds.append(f"{rgb} rg")
        if traco:
            cmds.append(f"{rgb} RG {_num(tam * 0.03)} w")
        cmds.append("BT 0 Tc 0 Tw 100 Tz 0 Ts " + ("2 Tr" if traco else "0 Tr"))
        cmds.append(f"/{nome} 1 Tf")
        m = (h.x * tam * esc, h.y * tam * esc, c.x * tam, c.y * tam, o.x, o.y)
        cmds.append(" ".join(_num(x) for x in m) + " Tm")
        cmds.append("[" + " ".join(tj) + "] TJ ET")
        i = j
    cmds.append("Q")
    # conteúdo novo por cima do que já existe, com o original isolado (q/Q) para não herdar a posição dele
    doc = page.parent
    xref = doc.get_new_xref()
    doc.update_object(xref, "<<>>")
    doc.update_stream(xref, b"q\n" + page.read_contents() + b"\nQ\n" + "\n".join(cmds).encode("latin-1") + b"\n")
    page.set_contents(xref)


# ------------------------------------------------------------------ montar o texto novo
@dataclass(eq=False)
class _Nova:
    """Letra do texto novo: `de` é a posição dela no texto antigo (None = digitada agora)."""
    c: str
    de: int | None
    l: Letra
    f: object = None
    d: str = ""
    larg: float = 0   # largura natural em pontos (sem redução)
    estica: float = 1  # raiz do esticamento horizontal do original (Tz)


def casar(antigas: list, novo: str) -> list[_Nova]:
    """Liga cada letra do texto novo à antiga; as digitadas herdam o estilo da vizinha."""
    velho = "".join(l.c for l in antigas)
    de: list[int | None] = [None] * len(novo)
    modelo: list[int | None] = [None] * len(novo)
    # o começo e o fim iguais casam direto (rápido e sem ambiguidade)
    p = 0
    while p < min(len(velho), len(novo)) and velho[p] == novo[p]:
        de[p] = p
        p += 1
    q = 0
    while q < min(len(velho), len(novo)) - p and velho[-1 - q] == novo[-1 - q]:
        de[len(novo) - 1 - q] = len(velho) - 1 - q
        q += 1
    va, na = velho[p:len(velho) - q], novo[p:len(novo) - q]
    for op, a0, a1, b0, b1 in difflib.SequenceMatcher(None, va, na, autojunk=False).get_opcodes():
        for k in range(b1 - b0):
            if op == "equal":
                de[p + b0 + k] = p + a0 + k
            elif op == "replace":
                modelo[p + b0 + k] = p + min(a0 + k, a1 - 1)
    out, ant = [], None
    for k, c in enumerate(novo):
        i = de[k] if de[k] is not None else modelo[k]
        if i is None:
            # inserida: estilo da anterior; no começo, da primeira letra
            i = ant if ant is not None else 0
        ant = i
        out.append(_Nova(c, de[k], antigas[i]))
    return out


def _preparar(ns: list, fontes: Fontes, muda: dict):
    """Fonte, largura natural e esticamento horizontal de cada letra."""
    por: dict = {}
    for n in ns:
        if n.c == "\n":
            continue
        n.f, n.d = fontes.para(n.c, n.l, muda)
        if n.f is None:
            raise ValueError("Nenhuma fonte disponível para escrever este texto.")
        n.larg = n.f.largura(n.d) * float(muda.get("size") or n.l.tam) / 1000
        if n.de is not None and isinstance(n.f, FontePdf) and n.l.lb > 0 and not n.l.lig and not n.c.isspace():
            natural = n.f.largura(n.d) * n.l.tam / 1000
            if natural > 0:
                por.setdefault((n.l.fonte, round(n.l.tam, 2)), []).append(n.l.lb / natural)
    # texto comprimido/esticado no original: a largura vista não bate com a natural da própria fonte
    for n in ns:
        v = por.get((n.l.fonte, round(n.l.tam, 2)))
        m = statistics.median(v) if v else 1
        if abs(m - 1) > 0.01 and 0.5 < m < 2:
            n.estica = m
            n.larg *= m


def _ligaduras(ns: list) -> dict:
    """Letras que o PDF desenhou grudadas num glifo só ("fi", "ti"): o MuPDF divide a largura por igual, o que
    não serve para desenhá-las separadas. Devolve o início de cada uma, pela largura natural."""
    out, i = {}, 0

    def fora(n):
        return n.l.lig and n.larg > 0

    while i < len(ns):
        j = i
        while j < len(ns) and fora(ns[j]) and (j == i or abs(ns[j].l.v - ns[i].l.v) < 0.1):
            j += 1
        if j - i >= 2:
            total, natural = ns[j - 1].l.u + ns[j - 1].l.lb - ns[i].l.u, sum(n.larg for n in ns[i:j])
            u = ns[i].l.u
            for n in ns[i:j]:
                out[id(n)] = u
                u += n.larg * total / natural
        i = max(j, i + 1)
    return out


def _larguras(ns: list, muda: dict) -> float:
    """Espaço extra entre letras do original (Tc), mediana das que ficaram."""
    ex = [n.l.av - n.larg for a, n in zip(ns, ns[1:]) if n.de is not None and not n.l.lig and not n.c.isspace() and isinstance(n.f, FontePdf) and not muda.get("size")]
    ex = [x for x in ex if abs(x) < 3]
    return statistics.median(ex) if len(ex) >= 3 else 0.0


def _quebrar(ns: list, larg1: float, larg: float, k: float, tc: float) -> list[list]:
    """Quebra em linhas nas larguras dadas (a primeira pode ter recuo). `k` = redução da letra."""
    linhas, atual, w, limite = [], [], 0.0, larg1
    palavra, wp = [], 0.0

    def fecha():
        nonlocal atual, w, limite
        while atual and atual[-1].c == " ":
            atual.pop()
        linhas.append(atual)
        atual, w, limite = [], 0.0, larg

    def junta():
        nonlocal atual, w, palavra, wp
        if not palavra:
            return
        if atual and w + wp > limite + 0.6:
            fecha()
        if not atual and wp > limite + 0.6:
            # palavra maior que a linha inteira: corta onde couber
            for n in palavra:
                x = (n.larg + tc) * k
                if atual and w + x > limite + 0.6:
                    fecha()
                atual.append(n)
                w += x
        else:
            atual += palavra
            w += wp
        palavra, wp = [], 0.0

    for n in ns:
        if n.c == "\n":
            junta()
            fecha()
            linhas[-1].append(n)  # marca quebra manual (não justifica)
        elif n.c == " ":
            junta()
            atual.append(n)
            w += (n.larg + tc) * k
        else:
            palavra.append(n)
            wp += (n.larg + tc) * k
    junta()
    while atual and atual[-1].c == " ":
        atual.pop()
    linhas.append(atual)
    return linhas


def reescrever(page, b: Bloco, novo: str, mover=(0.0, 0.0), muda: dict | None = None, largura: float | None = None, todas=None) -> dict:
    """Troca o texto do bloco. `mover` em pontos; `muda`: size, bold, italic, color, font; `largura` escolhida pelo usuário."""
    muda = {k: v for k, v in (muda or {}).items() if v is not None}
    d = b.dir
    du, dv = _uv(mover, d)
    antigas = b.sequencia()
    fontes = Fontes(page, antigas)
    novo = "".join(_limpa(c) if c != "\n" else c for c in novo.replace("\r\n", "\n").replace("\r", "\n")).rstrip()
    fontes.texto = novo
    if not novo.strip():
        apagar(page, antigas, d)
        return {"aviso": ""}
    cor_nova = muda.get("color")
    igual = novo == b.texto.rstrip()

    def item(n, u, v, k=1.0, esc=1.0):
        tam = float(muda.get("size") or n.l.tam) * k / n.estica
        cor = int(cor_nova.lstrip("#"), 16) if cor_nova else n.l.cor
        return (n.f, n.d, u, v, tam, cor, esc * n.estica ** 2, n.l.traco and "bold" not in muda, n.l.alfa,
                n.l.copias if muda.get("bold") is None else (), not cor_nova)

    ns = casar(antigas, novo)
    _preparar(ns, fontes, muda)

    # só mudou de lugar (ou de cor): cada letra vai exatamente para onde estava + deslocamento
    if igual and not largura and not (set(muda) - {"color"}):
        us = _ligaduras(ns)
        itens = [item(n, us.get(id(n), n.l.u) + du, n.l.v + dv) for n in ns if n.l.bbox]
        apagar(page, antigas, d)
        desenhar(page, itens, d)
        return {"aviso": ""}

    if mover != (0.0, 0.0) and todas is not None:
        limites(b, todas[0], todas[1], page, mover)
    tc = _larguras(ns, muda)
    ent = b.entrelinha * (float(muda["size"]) / b.linhas[0].tam if muda.get("size") else 1)
    varias = len(b.linhas) > 1
    v0 = b.linhas[0].v + dv
    esq = min(l.u0 for l in (b.linhas[1:] or b.linhas)) + du
    ini1 = b.linhas[0].u0 + du
    u1 = b.u1 + du
    tam = float(muda.get("size") or b.linhas[0].tam)
    max_linhas = 1 + max(0, int((b.livre_baixo - (v0 + tam * 0.2)) / ent + 0.02))
    max_linhas = max(max_linhas, len(b.linhas) if not muda.get("size") else 1)
    manuais = novo.count("\n") + 1
    aviso = ""

    # linhas antes da primeira mudança ficam intocadas
    fixas = 0
    if varias and not muda and not largura and mover == (0.0, 0.0):
        pos = 0
        seq = {id(l): i for i, l in enumerate(antigas)}
        muda_em = next((i for i, n in enumerate(ns) if n.de != i), len(ns))
        for ln in b.linhas:
            fim = seq[id(ln.letras[-1])] + 1
            if fim + 1 > muda_em or fim >= len(ns):
                break
            fixas, pos = fixas + 1, fim + (1 if fim < len(antigas) and antigas[fim].c == " " else 0)
        corpo = ns[pos:] if fixas else ns
    else:
        corpo = ns

    def larg_total(x, k=1.0):
        return sum((n.larg + tc) * k for n in x if n.c != "\n")

    k, esc = 1.0, 1.0
    if largura:
        cheia1 = cheia = float(largura)
        ini1 = esq = b.u0 + du
    elif varias:
        cheia, cheia1 = u1 - esq, u1 - ini1
    else:
        if b.alinha == "dir":
            cheia = u1 - b.livre_esq
        elif b.alinha == "centro":
            meio = (b.u0 + b.u1) / 2 + du
            cheia = 2 * min(meio - b.livre_esq, b.livre_dir - meio)
        else:
            cheia = b.livre_dir - ini1
        cheia1 = cheia
        maior = max(larg_total(p) for p in _partes(corpo))
        if maior > cheia + 0.6:
            # passou um pouquinho: aperta as letras na horizontal (quase não se nota)
            if maior * 0.93 <= cheia:
                esc = cheia / maior
                cheia = cheia1 = maior + 1
    linhas = []
    while True:
        linhas = _quebrar(corpo, cheia1 if not fixas else cheia, cheia, k, tc)
        if fixas + len(linhas) <= max(max_linhas if k == 1 else 1 + int((b.livre_baixo - (v0 + tam * k * 0.2)) / (ent * k) + 0.02), manuais) or k <= 0.72:
            break
        if fixas:
            # precisa diminuir: o bloco inteiro muda junto, senão fica com dois tamanhos
            fixas, corpo = 0, ns
            k = 1.0
        k -= 0.02
    if fixas + len(linhas) > max_linhas and k <= 0.72:
        aviso = "apertado"
    elif k < 0.97:
        aviso = "reduzido"

    itens, mantidas = [], set()
    for ln in b.linhas[:fixas]:
        mantidas |= {id(l) for l in ln.letras}
    for i, ln in enumerate(linhas):
        idx = fixas + i
        manual = bool(ln) and ln[-1].c == "\n"
        ln = [n for n in ln if n.c != "\n"]
        if not ln:
            continue
        # linha igual à que já estava no mesmo lugar: não mexe
        if varias and not muda and k == 1 and mover == (0.0, 0.0) and not largura and idx < len(b.linhas):
            velha = [l for l in b.linhas[idx].letras]
            if len(velha) == len(ln) and all(n.de is not None and n.l is l for n, l in zip(ln, velha)):
                mantidas |= {id(l) for l in velha}
                continue
        v = b.linhas[idx].v + dv if varias and k == 1 and idx < len(b.linhas) and not muda.get("size") else (b.linhas[-1].v + dv + (idx - len(b.linhas) + 1) * ent if varias and k == 1 and not muda.get("size") else v0 + idx * ent * k)
        w = larg_total(ln, k) * esc
        u = ini1 if idx == 0 else esq
        extra = 0.0
        if b.alinha == "dir" and not varias:
            u = u1 - w
        elif b.alinha == "centro" and not varias:
            u = (b.u0 + b.u1) / 2 + du - w / 2
        elif b.alinha == "just" and not manual and i < len(linhas) - 1:
            vaos = sum(n.c == " " for n in ln)
            sobra = (cheia1 if idx == 0 else cheia) - w
            if vaos and 0 < sobra < (cheia * 0.35):
                extra = sobra / vaos
        for n in ln:
            passo = (n.larg + tc) * k * esc + (extra if n.c == " " else 0)
            # no justificado o próprio espaço é esticado: um pulo depois dele pareceria outra coluna na próxima leitura
            itens.append(item(n, u, v, k, passo / (n.larg * k) if n.c == " " and n.larg > 0 and passo > 0 else esc))
            u += passo
    apagar(page, [l for l in antigas if id(l) not in mantidas], d)
    desenhar(page, itens, d)
    return {"aviso": aviso}


def _partes(ns: list) -> list[list]:
    out = [[]]
    for n in ns:
        if n.c == "\n":
            out.append([])
        else:
            out[-1].append(n)
    return out

