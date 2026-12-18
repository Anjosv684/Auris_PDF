import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { Bold, Check, Italic, Minus, Move, Plus, Trash2, X } from "lucide-react";
import { useActiveTab, useStore } from "../lib/store";
import { engineWarmup, type TextLine, type TextStyle } from "../lib/platform";
import { applyTextEdit, linesOf } from "../lib/textedit";
import { viewerApi } from "../lib/viewerApi";

const GENERIC = { sans: "Arial, Helvetica, sans-serif", serif: "\"Times New Roman\", Times, serif", mono: "\"Courier New\", Courier, monospace" };
const FONTS = ["Arial", "Calibri", "Cambria", "Courier New", "Georgia", "Segoe UI", "Tahoma", "Times New Roman", "Trebuchet MS", "Verdana"];
let warmed = false;

/** dx/dy e width em pontos do PDF; o texto digitado fica no próprio quadro (contenteditable). `at`: onde o usuário clicou. */
type Edit = { i: number; dx: number; dy: number; width?: number; style: TextStyle; at: [number, number] };
type Ghost = { i: number; dx: number; dy: number };
/** Edição enviada ao motor: fica desenhada no lugar até a página nova aparecer (`html` = como ficou o quadro). */
type Pending = { line: TextLine; dx: number; dy: number; html?: string; css?: React.CSSProperties; boxCss?: React.CSSProperties };

const css = (font: string | undefined, family: TextLine["family"]) => (font ? `"${font}", ` : "") + GENERIC[family];
/** Estilo em linha de um elemento (só as propriedades pedidas, ou todas). */
function cssOf(el: HTMLElement, only?: string[]): React.CSSProperties {
  const out: Record<string, string> = {};
  for (const k of only ?? [...el.style]) {
    const v = el.style.getPropertyValue(k);
    if (v) out[k.replace(/-([a-z])/g, (_, c) => c.toUpperCase())] = v;
  }
  return out as React.CSSProperties;
}

/**
 * Ferramenta "Editar texto":
 * passar o mouse destaca o texto • clicar edita • arrastar move para outro lugar.
 * Parágrafos inteiros são editados juntos e quebram linha sozinhos.
 */
export function TextEditLayer({ page, w, h }: { page: number; w: number; h: number }) {
  const tab = useActiveTab();
  const [lines, setLines] = useState<TextLine[] | null>(null);
  const [edit, setEdit] = useState<Edit | null>(null);
  const [ghost, setGhost] = useState<Ghost | null>(null);
  const [pend, setPend] = useState<Pending | null>(null);
  const [stale, setStale] = useState(false);
  const shown = useRef<{ id: string; page: number } | null>(null);
  const layer = useRef<HTMLDivElement>(null);
  const box = useRef<HTMLDivElement>(null);
  const input = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!warmed) {
      warmed = true;
      engineWarmup();
    }
  }, []);
  // só lê as páginas perto da que está na tela (em escaneados, cada leitura é um OCR)
  const near = !!tab && Math.abs(page + 1 - tab.page) <= 1;
  useEffect(() => {
    if (!tab || !near) return;
    let alive = true;
    // nova versão da mesma página (acabou de editar): continua mostrando o que havia até a leitura nova chegar
    const same = shown.current?.id === tab.id && shown.current.page === page;
    shown.current = { id: tab.id, page };
    if (same) setStale(true);
    else {
      setLines(null);
      setPend(null);
    }
    setEdit(null);
    setGhost(null);
    linesOf(tab, page).then(async (l) => {
      if (!alive) return;
      setLines(l);
      setStale(false);
    }).catch((e) => {
      if (!alive) return;
      setLines([]);
      setStale(false);
      setPend(null);
      useStore.getState().toast("Não foi possível ler o texto da página: " + ((e as Error)?.message || String(e)), "err");
    });
    return () => { alive = false; };
  }, [tab?.id, tab?.version, page, near]);

  // ao abrir: monta o texto com a formatação de cada trecho
  useLayoutEffect(() => {
    const el = input.current;
    if (!edit || !el || !lines) return;
    const l = lines[edit.i];
    el.replaceChildren(...(l.runs ?? [l]).map((r) => {
      const s = document.createElement("span");
      s.textContent = r.text;
      s.dataset.css = JSON.stringify({ font: r.font, family: r.family, bold: r.bold, italic: r.italic, size: r.size, color: r.color });
      return s;
    }));
  }, [edit?.i]);
  // estilo original de cada trecho + o que foi escolhido na barrinha
  useLayoutEffect(() => {
    if (!edit) return;
    input.current?.querySelectorAll<HTMLElement>("span[data-css]").forEach((s) => {
      const r = { ...JSON.parse(s.dataset.css!), ...edit.style };
      s.style.cssText = `font-size:calc(var(--scale-factor, 1) * ${r.size}px);font-weight:${r.bold ? 700 : 400};font-style:${r.italic ? "italic" : "normal"};color:${r.color}`;
      s.style.fontFamily = css(r.font, r.family);
    });
  }, [edit?.i, edit?.style]);
  // cursor onde o usuário clicou (depois do estilo, com as letras já no lugar)
  useLayoutEffect(() => {
    const el = input.current;
    if (!edit || !el) return;
    el.focus({ preventScroll: true });
    const sel = getSelection();
    const r = document.caretRangeFromPoint(...edit.at);
    if (r && el.contains(r.startContainer)) sel?.setBaseAndExtent(r.startContainer, r.startOffset, r.startContainer, r.startOffset);
    else {
      sel?.selectAllChildren(el);
      sel?.collapseToEnd();
    }
  }, [edit?.i]);

  const commitRef = useRef<() => boolean>(() => false);
  commitRef.current = () => {
    if (!edit || !lines || !tab) return false;
    const line = lines[edit.i];
    const text = (input.current?.innerText ?? line.text).replace(/ /g, " ").replace(/\s+$/, "");
    const moved = Math.abs(edit.dx) > 0.3 || Math.abs(edit.dy) > 0.3;
    const changed = text !== line.text.replace(/\s+$/, "") || moved || !!edit.width || Object.keys(edit.style).length > 0;
    if (changed) {
      // o quadro como está vira o texto provisório, no mesmo lugar e com a mesma formatação
      const el = input.current, b = box.current;
      setPend({ line, dx: edit.dx, dy: edit.dy, html: el?.innerHTML, css: el ? { ...cssOf(el), outline: "none", boxShadow: "none" } : undefined, boxCss: b ? cssOf(b, ["left", "top", "transform"]) : undefined });
      send(line, text, { move: moved ? [edit.dx, edit.dy] : undefined, width: edit.width, style: edit.style });
    }
    setEdit(null);
    return changed;
  };
  // clicar fora aplica (pelo clique, e não pela perda de foco: mexer na barrinha ou nas alças não pode fechar a edição)
  useEffect(() => {
    if (!edit) return;
    const down = (e: PointerEvent) => {
      if (box.current?.contains(e.target as Node)) return;
      // se gravou algo, este clique só encerra a edição; se não mudou nada, ele segue e já abre o próximo texto
      if (commitRef.current() && layer.current?.contains(e.target as Node)) {
        e.preventDefault();
        e.stopPropagation();
      }
    };
    window.addEventListener("pointerdown", down, true);
    return () => window.removeEventListener("pointerdown", down, true);
  }, [edit?.i]);

  if (!tab || !near) return null;
  /** Manda ao motor; se falhar, tira o texto provisório (o aviso de erro já aparece). */
  function send(line: TextLine, text: string, change: Parameters<typeof applyTextEdit>[5]) {
    const version = tab!.version;
    applyTextEdit(tab!, page, line, text, lines!, change).then((ok) => {
      if (!ok) return setPend(null);
      // o texto provisório sai no mesmo instante em que a página nova termina de ser desenhada (sem os dois juntos na tela)
      viewerApi.onRendered(page, version + 1, () => {
        layer.current?.querySelectorAll<HTMLElement>(".te-placed").forEach((e) => (e.style.display = "none"));
        setPend(null);
      });
    });
  }
  if (!lines) return <div className="te-layer"><div className="te-reading">Lendo o texto da página…</div></div>;
  const pct = (v: number, b: number) => `${(v / b) * 100}%`;
  const pt = (v: number) => `calc(var(--scale-factor, 1) * ${v}px)`;

  /** Arrasto em pontos do PDF. `onEnd` recebe se houve movimento de verdade (e não só um clique). */
  const drag = (ev: React.PointerEvent, onMove: (dx: number, dy: number) => void, onEnd?: (moved: boolean, dx: number, dy: number, e: PointerEvent) => void) => {
    if (ev.button !== 0) return;
    ev.preventDefault();
    ev.stopPropagation();
    const r = layer.current!.getBoundingClientRect();
    const k = r.width ? w / r.width : 1;
    const x = ev.clientX, y = ev.clientY;
    let moved = false;
    const move = (e: PointerEvent) => {
      moved ||= Math.hypot(e.clientX - x, e.clientY - y) > 4;
      if (moved) onMove((e.clientX - x) * k, (e.clientY - y) * k);
    };
    const stop = (e: PointerEvent) => {
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", stop);
      window.removeEventListener("pointercancel", stop);
      onEnd?.(moved, (e.clientX - x) * k, (e.clientY - y) * k, e);
    };
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", stop);
    window.addEventListener("pointercancel", stop);
  };

  const onLine = (ev: React.PointerEvent, i: number) =>
    drag(ev, (dx, dy) => setGhost({ i, dx, dy }), (moved, dx, dy, e) => {
      setGhost(null);
      if (e.type !== "pointerup") return;
      if (moved) {
        setPend({ line: lines[i], dx, dy });
        send(lines[i], lines[i].text.replace(/\s+$/, ""), { move: [dx, dy] });
      }
      else setEdit({ i, dx: 0, dy: 0, style: {}, at: [e.clientX, e.clientY] });
    });

  const rect = (l: TextLine, dx = 0, dy = 0): React.CSSProperties => {
    const [x0, y0, x1, y1] = l.bbox;
    return { left: pct(x0 + dx, w), top: pct(y0 + dy, h), width: pct(x1 - x0, w), height: pct(y1 - y0, h) };
  };
  /** Cor do papel atrás do texto (lida da página desenhada), para texto claro em faixa escura aparecer ao editar. */
  const paper = (l: TextLine) => {
    try {
      const c = layer.current?.closest(".page")?.querySelector<HTMLCanvasElement>("canvas");
      if (!c) return "#fff";
      const p = c.getContext("2d")!.getImageData(Math.max(0, Math.round(((l.bbox[0] - 1) / w) * c.width)), Math.round(((l.bbox[1] + l.bbox[3]) / 2 / h) * c.height), 1, 1).data;
      return p[3] < 200 ? "#fff" : `rgb(${p[0]}, ${p[1]}, ${p[2]})`;
    } catch {
      return "#fff";
    }
  };

  const hidden = edit?.i ?? ghost?.i ?? (pend ? lines.indexOf(pend.line) : -1);
  const mv = ghost ?? (pend && pend.html === undefined ? pend : null);
  const gl = ghost ? lines[ghost.i] : mv ? pend!.line : null;
  const pl = pend && pend.html !== undefined ? pend.line : null;

  return (
    <div ref={layer} className={`te-layer ${edit || ghost ? "te-editing" : ""} ${stale || pend ? "te-wait" : ""}`}>
      {lines.map((l, i) => (
        <div key={i} className={`te-line ${i === hidden ? "hidden" : ""}`} style={rect(l)} title="Clique para editar • arraste para mover" onPointerDown={(e) => onLine(e, i)} />
      ))}

      {gl && <>
        <div className={`te-mask ${ghost ? "" : "te-placed"}`} style={{ ...rect(gl), background: paper(gl) }} />
        <div className={`te-ghost ${ghost ? "" : "te-placed"}`} style={{
          ...rect(gl, mv!.dx, mv!.dy), background: paper(gl), fontSize: pt(gl.size), fontFamily: css(gl.font, gl.family), color: gl.color,
          fontWeight: gl.bold ? 700 : 400, fontStyle: gl.italic ? "italic" : "normal", lineHeight: pt(gl.leading), whiteSpace: gl.multi ? "pre-wrap" : "pre",
        }}>{gl.text}</div>
      </>}

      {pl && <>
        <div className="te-mask te-placed" style={{ ...rect(pl), background: paper(pl) }} />
        <div className="te-box te-placed" style={pend!.boxCss}>
          <div className="te-input" style={pend!.css} dangerouslySetInnerHTML={{ __html: pend!.html ?? "" }} />
        </div>
      </>}

      {edit && (() => {
        const l = lines[edit.i];
        const [x0, y0, x1] = l.bbox;
        const cur = { font: l.font, bold: l.bold, italic: l.italic, size: l.size, color: l.color, ...edit.style };
        const set = (s: TextStyle) => setEdit((e) => e && { ...e, style: { ...e.style, ...s } });
        const lead = (l.leading / l.size) * cur.size;
        const fixed = edit.width ?? (l.multi ? l.maxw : undefined);
        const align = edit.width ? "left" : l.align;
        // canto preso: esquerda, direita ou centro, conforme o alinhamento do original
        const ax = align === "right" ? x1 : align === "center" ? (x0 + x1) / 2 : x0;
        // a linha de base do quadro cai em cima da original
        const top = y0 + l.size * 0.88 - ((lead / cur.size - 1.117) / 2 + 0.905) * cur.size;
        const bg = paper(l);
        return <>
          <div className="te-mask" style={{ ...rect(l), background: bg }} />
          <div ref={box} className={`te-box ${y0 / h < 0.08 ? "low" : ""} ${x0 / w > 0.55 ? "end" : ""}`} onPointerDown={(e) => e.stopPropagation()}
            style={{ left: pct(ax + edit.dx, w), top: pct(top + edit.dy, h), transform: align === "right" ? "translateX(-100%)" : align === "center" ? "translateX(-50%)" : undefined }}>
            <div className="te-bar">
              <button title="Arraste para mover o texto (ou Alt + setas)" className="te-move" onPointerDown={(e) => {
                const { dx: ox, dy: oy } = edit;
                drag(e, (dx, dy) => setEdit((s) => s && { ...s, dx: ox + dx, dy: oy + dy }), () => input.current?.focus());
              }}><Move size={14} /></button>
              <select title="Fonte" value={edit.style.font ?? ""} onChange={(e) => {
                const { font: _, ...rest } = edit.style;
                setEdit({ ...edit, style: e.target.value ? { ...rest, font: e.target.value } : rest });
              }}>
                <option value="">{l.scanned ? "Parecida com a original" : "Fonte original"}</option>
                {FONTS.map((f) => <option key={f} value={f}>{f}</option>)}
              </select>
              <button title="Diminuir a letra" onClick={() => set({ size: Math.max(3, Math.round((cur.size - 0.5) * 2) / 2) })}><Minus size={13} /></button>
              <span className="te-size">{Number(cur.size.toFixed(1)).toLocaleString("pt-BR")}</span>
              <button title="Aumentar a letra" onClick={() => set({ size: Math.min(200, Math.round((cur.size + 0.5) * 2) / 2) })}><Plus size={13} /></button>
              <button title="Negrito (Ctrl+B)" className={cur.bold ? "on" : ""} onClick={() => set({ bold: !cur.bold })}><Bold size={14} /></button>
              <button title="Itálico (Ctrl+I)" className={cur.italic ? "on" : ""} onClick={() => set({ italic: !cur.italic })}><Italic size={14} /></button>
              <input type="color" title="Cor do texto" value={cur.color} onChange={(e) => set({ color: e.target.value })} />
              <button title="Apagar este texto" onClick={() => { input.current!.textContent = ""; commitRef.current(); }}><Trash2 size={14} /></button>
              <i />
              <button title="Cancelar (Esc)" onClick={() => setEdit(null)}><X size={15} /></button>
              <button title="Aplicar (Enter)" className="ok" onClick={() => commitRef.current()}><Check size={15} /></button>
            </div>
            <div ref={input} className="te-input" contentEditable="plaintext-only" suppressContentEditableWarning spellCheck={false}
              style={{
                width: fixed ? pt(fixed + 1) : "max-content", maxWidth: fixed ? undefined : pt(l.maxw + 2), minWidth: pt(fixed ? 10 : Math.min(x1 - x0, 40)),
                fontSize: pt(cur.size), lineHeight: pt(lead), fontFamily: css(cur.font, l.family), color: cur.color, background: bg, caretColor: cur.color,
                textAlign: align, textIndent: l.multi && !edit.width ? pt(l.indent) : undefined,
              }}
              onKeyDown={(e) => {
                e.stopPropagation();
                const k = e.key.toLowerCase();
                if (k === "enter" && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); commitRef.current(); }
                else if (k === "escape") { e.preventDefault(); setEdit(null); }
                else if (e.ctrlKey && k === "s") { e.preventDefault(); commitRef.current(); }
                else if (e.ctrlKey && k === "b") { e.preventDefault(); set({ bold: !cur.bold }); }
                else if (e.ctrlKey && k === "i") { e.preventDefault(); set({ italic: !cur.italic }); }
                else if (e.altKey && k.startsWith("arrow")) {
                  e.preventDefault();
                  const n = e.shiftKey ? 10 : 1;
                  const dx = k === "arrowleft" ? -n : k === "arrowright" ? n : 0, dy = k === "arrowup" ? -n : k === "arrowdown" ? n : 0;
                  setEdit((s) => s && { ...s, dx: s.dx + dx, dy: s.dy + dy });
                }
              }} />
            {!l.scanned && align !== "right" && align !== "center" && (
              <div className="te-width" title="Arraste para mudar a largura (o texto quebra linha sozinho)" onPointerDown={(e) => {
                const r = input.current!.getBoundingClientRect(), p = layer.current!.getBoundingClientRect();
                const start = (r.width * w) / p.width;
                drag(e, (dx) => setEdit((s) => s && { ...s, width: Math.max(l.size * 2, Math.min(w - x0 - s.dx - 4, start + dx)) }), () => input.current?.focus());
              }} />
            )}
            <div className="te-tip">Enter aplica • Shift+Enter quebra linha • Esc cancela</div>
          </div>
        </>;
      })()}
    </div>
  );
}
