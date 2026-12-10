"""Ponte entre o Auris PDF (Tauri) e os motores PyMuPDF.

Uso:
  auris-compress <entrada.pdf> <saida.pdf> <leve|media|forte> <cinza 0|1>
  auris-compress ocr <entrada.pdf> <saida.pdf> <pasta-tessdata> [forcar 0|1]
  auris-compress word <entrada.pdf> <saida.docx> [pasta-tessdata]
  auris-compress serve      (edição de texto: JSON por linha no stdin/stdout)

Durante o trabalho imprime linhas "PROGRESSO <feitas> <total>".
No fim imprime uma linha JSON com o resultado, ou {"erro": "..."} com código de saída 1.
"""
import json
import os
import sys

NIVEL = {"leve": "Leve", "media": "Média", "forte": "Forte"}


def progresso(feitas: int, total: int):
    print(f"PROGRESSO {feitas} {total}", flush=True)


def descriptografar(entrada: str, saida: str) -> dict:
    """Tira a criptografia de PDFs que abrem sem senha (só restrições de permissão,
    comum em certidões e documentos de órgãos públicos)."""
    import pymupdf
    doc = pymupdf.open(entrada)
    try:
        if doc.needs_pass and not doc.authenticate(""):
            raise ValueError("PDF protegido por senha")
        doc.save(saida, encryption=pymupdf.PDF_ENCRYPT_NONE, garbage=1)
    finally:
        doc.close()
    return {"ok": True}


def servir() -> int:
    """Modo servidor: uma requisição JSON por linha no stdin, uma resposta JSON por linha no stdout.
    Fica aberto enquanto o usuário edita (evita os ~3 s de abertura a cada edição)."""
    sys.stdin.reconfigure(encoding="utf-8")
    # o stdout é só das respostas: avisos do MuPDF sobre PDFs com defeito saíam por ele e quebravam a conversa com o app
    canal = os.fdopen(os.dup(1), "w", encoding="utf-8", newline="\n")
    nulo = os.open(os.devnull, os.O_WRONLY)
    os.dup2(nulo, 1)
    os.dup2(nulo, 2)
    for linha in sys.stdin:
        if not linha.strip():
            continue
        try:
            req = json.loads(linha)
            cmd = req.get("cmd")
            if cmd == "edit":
                from edit_text import editar
                r = editar(req["in"], req["out"], req["edits"])
            elif cmd == "lines":
                from edit_text import linhas
                r = {"lines": linhas(req["in"], int(req["page"]), req.get("tessdata"))}
            elif cmd == "decrypt":
                r = descriptografar(req["in"], req["out"])
            elif cmd == "ping":
                r = {"ok": True}
            else:
                r = {"erro": f"Comando desconhecido: {cmd}"}
        except Exception as e:  # noqa: BLE001
            r = {"erro": str(e) or e.__class__.__name__}
        print(json.dumps(r, ensure_ascii=False), file=canal, flush=True)
    return 0


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        args = sys.argv[1:]
        if args and args[0] == "serve":
            return servir()
        if args and args[0] == "word":
            entrada, saida = args[1:3]
            tessdata = args[3] if len(args) > 3 and args[3] else None
            from word import para_word
            r = para_word(entrada, saida, tessdata, progresso=progresso)
        elif args and args[0] == "ocr":
            entrada, saida, tessdata = args[1:4]
            forcar = len(args) > 4 and args[4] == "1"
            from ocr import ocr
            r = ocr(entrada, saida, tessdata, forcar=forcar, progresso=progresso)
        else:
            entrada, saida, nivel, cinza = args[:4]
            from compressor import comprimir
            r = comprimir(entrada, saida, NIVEL[nivel.lower()], cinza == "1")
        print(json.dumps(r), flush=True)
        return 0
    except Exception as e:  # noqa: BLE001
        msg = str(e) or e.__class__.__name__
        print(json.dumps({"erro": msg}, ensure_ascii=False), flush=True)
        return 1


if __name__ == "__main__":
    sys.exit(main())
