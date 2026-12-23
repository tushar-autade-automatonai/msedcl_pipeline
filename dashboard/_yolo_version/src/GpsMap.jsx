import L from "leaflet";
import { useEffect, useRef, useState } from "react";

const COLOR = { high: "#22c55e", medium: "#f59e0b", low: "#ef4444" };

export default function GpsMap({ gps }) {
  const el = useRef(null);
  const [online, setOnline] = useState(false);
  const points = gps.rows.filter((r) => r.lat != null);

  useEffect(() => {
    if (!points.length && !gps.track.length) return;
    const map = L.map(el.current);
    if (online)
      L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png",
                  { maxZoom: 19, attribution: "© OpenStreetMap contributors" }).addTo(map);
    const layers = [];
    if (gps.track.length) layers.push(L.polyline(gps.track, { color: "#38bdf8", weight: 2, opacity: 0.7 }).addTo(map));
    for (const p of points) {
      const tip = document.createElement("div");
      tip.textContent = `${p.sequence}. ${p.name} (${p.source}, ${p.confidence})`;
      layers.push(L.circleMarker([p.lat, p.lon], { radius: 8, color: "#fff", weight: 1.5,
        fillColor: COLOR[p.confidence], fillOpacity: 0.95 }).bindTooltip(tip).addTo(map));
    }
    map.fitBounds(L.featureGroup(layers).getBounds().pad(0.2), { maxZoom: 18 });
    L.control.scale({ imperial: false }).addTo(map);
    return () => map.remove();
  }, [gps, online]);

  if (!points.length && !gps.track.length)
    return <p className="card">No valid GPS records, so there is nothing to show on a map.</p>;
  return (
    <div className="card">
      <label className="mb-2 flex items-center gap-2 text-sm">
        <input type="checkbox" checked={online} onChange={(e) => setOnline(e.target.checked)} />
        Online street basemap (needs internet; the tile server sees which area you view)
      </label>
      <div ref={el} className="h-[46vh] rounded" />
      <p className="mt-1 text-xs text-slate-500">Blue line: SRT track. Points: images (green high, amber medium, red low confidence).</p>
    </div>
  );
}
