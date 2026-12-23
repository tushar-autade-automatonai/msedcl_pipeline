import { useEffect, useRef, useState } from "react";

/** Image with SVG box overlay. Wheel = zoom, drag = pan, "draw" mode = drag a new box. */
export default function Viewer({ src, size, detections = [], colors = {}, showScores = true, draw = false, onDraw,
                                 height = "62vh" }) {
  const box = useRef(null);
  const [view, setView] = useState({ k: 1, x: 0, y: 0 });
  const [drag, setDrag] = useState(null);
  const [width, height_] = size || [1600, 900];
  const fit = () => setView({ k: 1, x: 0, y: 0 });
  useEffect(fit, [src]);

  useEffect(() => {
    const el = box.current;
    const wheel = (e) => {
      e.preventDefault();
      const r = el.getBoundingClientRect();
      const px = e.clientX - r.left, py = e.clientY - r.top;
      setView((v) => {
        const k = Math.min(12, Math.max(1, v.k * (e.deltaY < 0 ? 1.2 : 1 / 1.2)));
        return k === 1 ? { k, x: 0, y: 0 } : { k, x: px - ((px - v.x) * k) / v.k, y: py - ((py - v.y) * k) / v.k };
      });
    };
    el.addEventListener("wheel", wheel, { passive: false });
    return () => el.removeEventListener("wheel", wheel);
  }, []);

  // pointer position in image pixels (the SVG's own transform includes zoom and pan)
  const toImage = (e) => {
    const svg = box.current.querySelector("svg");
    const p = new DOMPoint(e.clientX, e.clientY).matrixTransform(svg.getScreenCTM().inverse());
    return [p.x, p.y];
  };
  const down = (e) => {
    e.currentTarget.setPointerCapture(e.pointerId);
    setDrag(draw ? { a: toImage(e), b: toImage(e) } : { sx: e.clientX - view.x, sy: e.clientY - view.y });
  };
  const move = (e) => {
    if (!drag) return;
    if (draw) setDrag({ ...drag, b: toImage(e) });
    else setView({ ...view, x: e.clientX - drag.sx, y: e.clientY - drag.sy });
  };
  const up = () => {
    if (drag && draw) onDraw?.([...drag.a, ...drag.b]);
    setDrag(null);
  };
  const stroke = Math.max(2, width / 500) / Math.sqrt(view.k);
  const font = Math.max(14, width / 60) / Math.sqrt(view.k);

  return (
    <div className="relative">
      <div ref={box} style={{ height }} onPointerDown={down} onPointerMove={move} onPointerUp={up}
           className={`overflow-hidden rounded bg-black select-none touch-none ${draw ? "cursor-crosshair" : "cursor-grab"}`}>
        <div className="h-full w-full" style={{ transform: `translate(${view.x}px,${view.y}px) scale(${view.k})`, transformOrigin: "0 0" }}>
          <svg viewBox={`0 0 ${width} ${height_}`} className="h-full w-full">
            <image href={src} width={width} height={height_} />
            {detections.map((d) => {
              const [x1, y1, x2, y2] = d.box, color = colors[d.cls] || "#fff";
              return (
                <g key={d.id}>
                  <rect x={x1} y={y1} width={x2 - x1} height={y2 - y1} fill="none" stroke={color} strokeWidth={stroke} />
                  <text x={x1} y={Math.max(font, y1 - font * 0.3)} fontSize={font} fill={color} stroke="#000"
                        strokeWidth={font / 8} paintOrder="stroke">
                    #{d.number} {d.cls}{showScores ? (d.source === "manual" ? " manual" : ` ${d.conf.toFixed(2)}`) : ""}
                  </text>
                </g>
              );
            })}
            {drag && draw && (
              <rect x={Math.min(drag.a[0], drag.b[0])} y={Math.min(drag.a[1], drag.b[1])}
                    width={Math.abs(drag.b[0] - drag.a[0])} height={Math.abs(drag.b[1] - drag.a[1])}
                    fill="none" stroke="#fff" strokeDasharray="12 8" strokeWidth={stroke} />
            )}
          </svg>
        </div>
      </div>
      <div className="absolute top-2 right-2 flex gap-1">
        <button className="btn bg-black/70 text-white" onClick={fit}>Fit</button>
        <button className="btn bg-black/70 text-white" onClick={() => box.current.requestFullscreen()}>Full screen</button>
      </div>
    </div>
  );
}
