import L from "leaflet";
import { useEffect, useRef, useState } from "react";
import { api } from "./api.js";

export default function LinkMap({ project }) {
  const el = useRef(null);
  const [online, setOnline] = useState(false);
  const [links, setLinks] = useState([]);
  const poles = project.poles.filter((p) => p.lat != null);

  useEffect(() => {
    api(`/projects/${project.id}/connections`)
      .then((g) => setLinks(g.features.filter((f) => f.geometry.type === "LineString"))).catch(() => setLinks([]));
  }, [project.id, project.stages.connect.updated]);

  useEffect(() => {
    if (!poles.length) return;
    const map = L.map(el.current, { zoomAnimation: false }).setView([poles[0].lat, poles[0].lon], 17); // a view must exist before lines are added
    if (online)
      L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png",
                  { maxZoom: 19, attribution: "© OpenStreetMap contributors" }).addTo(map);
    const layers = links.map((f) => L.geoJSON(f, { style: { color: f.properties?.flagged ? "#ef4444" : "#38bdf8", weight: 3 } }).addTo(map));
    for (const p of poles)
      layers.push(L.circleMarker([p.lat, p.lon], { radius: 8, color: "#fff", weight: 1.5, fillColor: "#22c55e", fillOpacity: 0.95 })
        .bindTooltip(p.pole_id, { permanent: poles.length <= 40, direction: "top" }).addTo(map));
    map.fitBounds(L.featureGroup(layers).getBounds().pad(0.25), { maxZoom: 19, animate: false });
    L.control.scale({ imperial: false }).addTo(map);
    return () => map.remove();
  }, [links, online, project.stages.connect.updated]);

  if (!poles.length) return <p className="card">No pole has coordinates, so there is nothing to show on a map.</p>;
  return (
    <div className="card">
      <label className="mb-2 flex items-center gap-2 text-sm">
        <input type="checkbox" checked={online} onChange={(e) => setOnline(e.target.checked)} />
        Online street basemap (needs internet; the tile server sees which area you view)
      </label>
      <div ref={el} className="h-[52vh] rounded" />
      <p className="mt-1 text-xs text-slate-500">{poles.length} pole(s), {links.length} link(s). Red link: low confidence.</p>
    </div>
  );
}
