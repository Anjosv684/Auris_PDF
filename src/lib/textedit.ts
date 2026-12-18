// Edição do texto original do PDF: o motor apaga o texto e reescreve no mesmo lugar, com a fonte do próprio PDF.
// Em páginas escaneadas, a linha vem do OCR e a edição repinta o papel e escreve por cima.
import { useStore } from "./store";
import { buildPdf } from "./export";
import { editTextNative, textLines, type TextLine, type TextStyle } from "./platform";
import type { Tab } from "./types";
import { track } from "./telemetry";

const cache = new Map<string, Promise<TextLine[]>>();

/** Linhas editáveis de uma página (em cache por versão do documento). */
export function linesOf(t: Tab, page: number): Promise<TextLine[]> {
  const key = `${t.id}:${t.version}:${page}`;
  let p = cache.get(key);
  if (!p) {
    p = textLines(t.bytes, page);
    p.catch(() => cache.delete(key));
    cache.set(key, p);
  }
  return p;
}

type Change = { move?: [number, number]; width?: number; style?: TextStyle };

/**
 * `move`: deslocamento [dx, dy] em pontos do PDF; `width`: largura escolhida; `style`: só o que foi trocado na barrinha.
 * Sem tela de espera: quem chama mostra o texto novo no lugar enquanto o motor grava. Devolve se deu certo.
 */
export async function applyTextEdit(t: Tab, page: number, line: TextLine, text: string, pageLines: TextLine[], change: Change = {}): Promise<boolean> {
  const onlyMove = !!change.move && text === line.text.replace(/\s+$/, "") && !change.width && !Object.keys(change.style ?? {}).length;
  track(onlyMove ? "mover_texto" : "editar_texto", { escaneado: !!line.scanned });
  const st = useStore.getState();
  try {
    // formulários preenchidos entram no PDF antes; anotações continuam como objetos
    const base = t.formDirty ? await buildPdf({ ...t, objects: [] }) : t.bytes;
    const edit = {
      page, rect: line.bbox, text, original: line.text, ...change,
      ...(line.scanned && {
        scanned: true, maxw: line.maxw, words: line.words,
        // outras linhas da página: ajudam o motor a reconhecer a fonte do documento
        context: pageLines.filter((l) => l.scanned && l !== line && l.text.length >= 6).slice(0, 10).map((l) => ({ rect: l.bbox, text: l.text })),
      }),
    };
    const out = await editTextNative(base, [edit]);
    useStore.getState().replaceBytes(t.id, out.bytes, { record: true, keepObjects: true });
    if (out.fit === 1) st.toast("O texto não cabia no espaço, então a letra diminuiu um pouco.", "info");
    if (out.fit === 2) st.toast("Não havia espaço livre para tudo isso. Confira se encostou em outro texto: dá para arrastar ou diminuir a letra.", "info");
    return true;
  } catch (e) {
    st.toast((e as Error).message || String(e), "err");
    return false;
  }
}
