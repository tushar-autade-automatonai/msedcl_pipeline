import { useEffect, useRef, useState } from "react";

/** Image viewer: wheel = zoom, drag = pan, full screen. */
export default function Viewer({ src, height = "58vh" }) {
  const box = useRef(null);
  const [view, setView] = useState({ k: 1, x: 0, y: 0 });
  const [drag, setDrag] = useState(null);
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
  return (
    <div className="relative">
      <div ref={box} style={{ height }} className="cursor-grab touch-none select-none overflow-hidden rounded bg-black"
           onPointerDown={(e) => { e.currentTarget.setPointerCapture(e.pointerId); setDrag([e.clientX - view.x, e.clientY - view.y]); }}
           onPointerMove={(e) => drag && setView({ ...view, x: e.clientX - drag[0], y: e.clientY - drag[1] })}
           onPointerUp={() => setDrag(null)}>
        <img src={src} draggable="false" className="h-full w-full object-contain"
             style={{ transform: `translate(${view.x}px,${view.y}px) scale(${view.k})`, transformOrigin: "0 0" }} />
      </div>
      <div className="absolute right-2 top-2 flex gap-1">
        <button className="btn bg-black/70 text-white" onClick={fit}>Fit</button>
        <button className="btn bg-black/70 text-white" onClick={() => box.current.requestFullscreen()}>Full screen</button>
      </div>
    </div>
  );
}
