import { useEffect, useRef, useState } from "react";
import {
  Viewer,
  CallbackProperty,
  Cartesian2,
  Cartesian3,
  Color,
  Rectangle,
  Math as CesiumMath,
  UrlTemplateImageryProvider,
  PointPrimitiveCollection,
  BillboardCollection,
  NearFarScalar,
  ScreenSpaceEventHandler,
  ScreenSpaceEventType,
  Cartographic,
  EllipsoidTerrainProvider,
  CesiumTerrainProvider,
  IonResource,
  ArcType,
  BoundingSphere,
  HeadingPitchRange,
  EllipsoidalOccluder,
  SceneMode,
  CameraEventAggregator,
  CameraEventType,
  type Entity,
} from "cesium";
import "cesium/Build/Cesium/Widgets/widgets.css";
import CesiumNavigation from "cesium-navigation-es6";
import {
  api,
  type Catalog,
  type Earthquake,
  type Station,
  type Value,
} from "./api";

const defaults = [
  "#ef4444",
  "#f97316",
  "#eab308",
  "#10b981",
  "#06b6d4",
  "#8b5cf6",
];
type StreamingSession = { mode: "replay" | "realtime"; name: string };
const sessionSource = ({ mode, name }: StreamingSession) => `${mode}/${encodeURIComponent(name)}`;
const depthLabels = ["< 5", "5–10", "10–15", "15–25", "25–40", "≥ 40"];
const depthBand = (depth: number) => {
  const index = [5, 10, 15, 25, 40].findIndex((limit) => depth < limit);
  return index < 0 ? 5 : index;
};
const terrainToken = (import.meta as ImportMeta & {
  env: { VITE_CESIUM_ION_TOKEN?: string };
}).env.VITE_CESIUM_ION_TOKEN;
const basemaps = {
  osm: {
    label: "OpenStreetMap",
    url: "https://tile.openstreetmap.org/{z}/{x}/{y}.png",
    credit: "© OpenStreetMap contributors",
    max: 19,
  },
  satellite: {
    label: "Satellite · Esri",
    url: "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
    credit: "Tiles © Esri",
    max: 19,
  },
  topo: {
    label: "OpenTopoMap",
    url: "https://tile.opentopomap.org/{z}/{x}/{y}.png",
    credit: "© OpenStreetMap contributors, SRTM | © OpenTopoMap",
    max: 17,
  },
  esri_topo: {
    label: "Esri World Topo",
    url: "https://server.arcgisonline.com/ArcGIS/rest/services/World_Topo_Map/MapServer/tile/{z}/{y}/{x}",
    credit: "Tiles © Esri",
    max: 19,
  },
};
type Bounds = {
  minlatitude: number;
  maxlatitude: number;
  minlongitude: number;
  maxlongitude: number;
};
const boundsFill = Color.fromCssColorString("#22d3ee").withAlpha(0.4);

export default function SeismicMap({
  geography,
  revision,
  preview = false,
  onBounds,
}: {
  geography: Record<string, Value>;
  revision?: number;
  preview?: boolean;
  onBounds?: (bounds: Bounds) => void;
}) {
  const host = useRef<HTMLDivElement>(null),
    viewer = useRef<Viewer | null>(null);
  const eventPoints = useRef<PointPrimitiveCollection | null>(null),
    stationPoints = useRef<BillboardCollection | null>(null);
  const depthLabelsEntities = useRef<Entity[]>([]);
  const surfaceMarkers = useRef<Array<{ position: Cartesian3; show: boolean }>>([]);
  const minimapHost = useRef<HTMLDivElement>(null),
    cameraArrow = useRef<SVGSVGElement>(null);
  const pitchArrow = useRef<SVGGElement>(null),
    pitchLabel = useRef<HTMLSpanElement>(null);
  const cameraDepth = useRef<HTMLSpanElement>(null),
    mouseCoordinates = useRef<HTMLSpanElement>(null);
  const minimap = useRef<Viewer | null>(null),
    minimapWidth = useRef(100000);
  const [underground, setUnderground] = useState(false);
  const [source, setSource] = useState("gamma"),
    [basemap, setBasemap] = useState<keyof typeof basemaps>("osm");
  const [sessions, setSessions] = useState<StreamingSession[]>([]);
  const [opacity, setOpacity] = useState(1);
  const [terrainEnabled, setTerrainEnabled] = useState(false);
  const [terrainLoading, setTerrainLoading] = useState(false);
  const [terrainError, setTerrainError] = useState("");
  const [pointScale, setPointScale] = useState(1.5);
  const [depthGrid, setDepthGrid] = useState(true);
  const [gridStep, setGridStep] = useState(5);
  const [gridOpacity, setGridOpacity] = useState(1);
  const [offset, setOffset] = useState(0),
    [colors, setColors] = useState(() => {
      try {
        const saved = JSON.parse(
          localStorage.getItem("seimlai-depth-colors") ?? "null",
        );
        return Array.isArray(saved) &&
          saved.length === 6 &&
          saved.every((c) => typeof c === "string" && /^#[0-9a-f]{6}$/i.test(c))
          ? (saved as string[])
          : defaults;
      } catch {
        return defaults;
      }
    });
  const [stationColor, setStationColor] = useState("#2563eb");
  const [hoveredDepth, setHoveredDepth] = useState<number | null>(null);
  const [legendMenu, setLegendMenu] = useState<number | null>(null);
  const [visibleDepths, setVisibleDepths] = useState(() => depthLabels.map(() => true));
  const [catalog, setCatalog] = useState<Catalog>({ events: [], stations: [] }),
    [error, setError] = useState("");
  const [ready, setReady] = useState(false),
    [loading, setLoading] = useState(false),
    [refresh, setRefresh] = useState(0);
  const [selected, setSelected] = useState<Earthquake | Station | null>(null);
  const [surfaceEvents, setSurfaceEvents] = useState(!preview);
  const [drawing, setDrawing] = useState(false),
    [anchored, setAnchored] = useState(false);
  const drawnBoundsKey = useRef<string | null>(null);
  const onBoundsRef = useRef(onBounds);
  onBoundsRef.current = onBounds;
  const geo = Object.fromEntries(
    ["minlatitude", "maxlatitude", "minlongitude", "maxlongitude"].map((k) => [
      k,
      Number(geography[k]),
    ]),
  ) as Bounds;
  const geoKey = JSON.stringify(geo);
  const validBounds =
    Object.values(geo).every(Number.isFinite) &&
    geo.minlatitude < geo.maxlatitude &&
    geo.minlongitude < geo.maxlongitude &&
    geo.minlatitude >= -90 &&
    geo.maxlatitude <= 90 &&
    geo.minlongitude >= -180 &&
    geo.maxlongitude <= 180;

  useEffect(() => {
    setLegendMenu(null);
    setHoveredDepth(null);
  }, [catalog]);

  function zoomMinimap(factor: number) {
    if (!minimap.current || !viewer.current) return;
    minimapWidth.current = Math.max(1000, Math.min(40000000, minimapWidth.current * factor));
    const position = viewer.current.camera.positionCartographic;
    minimap.current.camera.setView({
      destination: Cartesian3.fromRadians(position.longitude, position.latitude, minimapWidth.current),
    });
    minimap.current.scene.requestRender();
  }

  function fit() {
    if (!validBounds) return;
    viewer.current?.camera.flyTo({
      destination: Rectangle.fromDegrees(
        geo.minlongitude,
        geo.minlatitude,
        geo.maxlongitude,
        geo.maxlatitude,
      ),
      duration: 0.8,
    });
  }

  function depthView() {
    const positions = catalog.events
      .filter((event) => event.depth_km !== null && Number.isFinite(event.depth_km) && Number.isFinite(event.latitude) && Number.isFinite(event.longitude))
      .map((event) => Cartesian3.fromDegrees(event.longitude, event.latitude, offset - event.depth_km! * 1000));
    if (!positions.length || !viewer.current) return;
    const sphere = BoundingSphere.fromPoints(positions);
    viewer.current.camera.flyToBoundingSphere(sphere, {
      offset: new HeadingPitchRange(0, CesiumMath.toRadians(-20), Math.max(sphere.radius * 2.8, 20000)),
      duration: matchMedia("(prefers-reduced-motion: reduce)").matches ? 0 : 0.8,
    });
  }

  useEffect(() => {
    let v: Viewer;
    try {
      v = new Viewer(host.current!, {
        baseLayer: false,
        terrainProvider: new EllipsoidTerrainProvider(),
        animation: false,
        timeline: false,
        baseLayerPicker: false,
        geocoder: false,
        homeButton: false,
        sceneModePicker: false,
        navigationHelpButton: false,
        fullscreenButton: preview,
        fullscreenElement: host.current!.parentElement!,
        infoBox: false,
        selectionIndicator: false,
        requestRenderMode: true,
      });
    } catch (problem) {
      setError(`3D viewer could not start: ${String(problem)}`);
      return;
    }
    viewer.current = v;
    // Surface markers use an artificial depth; camera navigation must pick the globe instead.
    v.scene.useDepthPicking = preview;
    // The package's declarations omit its public destroy method.
    const navigation = preview ? null : new CesiumNavigation(v, {
      enableCompass: true,
      enableCompassOuterRing: true,
      enableZoomControls: false,
      enableDistanceLegend: false,
    }) as CesiumNavigation & { destroy(): void };
    const zoomInput = preview ? null : new CameraEventAggregator(v.scene.canvas);
    const zoom = (distance: number) => {
      const scale = Math.max(1, Math.abs(v.camera.positionCartographic.height) / 20000);
      v.camera.moveForward(distance * 1.5 * scale);
      v.scene.requestRender();
    };
    if (!preview) v.scene.screenSpaceCameraController.enableZoom = false;
    const removeZoom = zoomInput ? v.scene.preUpdate.addEventListener(() => {
      const belowSurface = v.scene.cameraUnderground;
      v.scene.screenSpaceCameraController.enableRotate = !belowSurface;
      if (belowSurface && zoomInput.isMoving(CameraEventType.LEFT_DRAG)) {
        const movement = zoomInput.getMovement(CameraEventType.LEFT_DRAG);
        const metersPerPixel = Math.max(20000, Math.abs(v.camera.positionCartographic.height)) * 0.002;
        v.camera.moveRight((movement.startPosition.x - movement.endPosition.x) * metersPerPixel);
        v.camera.moveUp((movement.endPosition.y - movement.startPosition.y) * metersPerPixel);
        v.scene.requestRender();
      }
      for (const type of [CameraEventType.WHEEL, CameraEventType.RIGHT_DRAG, CameraEventType.PINCH]) {
        if (!zoomInput.isMoving(type)) continue;
        const movement = zoomInput.getMovement(type);
        const positions = type === CameraEventType.PINCH ? movement.distance : movement;
        // Wheel deltas are radians × 7.5; pinch distances are quarter-pixels in Cesium.
        const metersPerUnit = type === CameraEventType.WHEEL ? 1000 / (5 * Math.PI) : type === CameraEventType.PINCH ? 40 : 10;
        const dragSpeed = belowSurface && type === CameraEventType.RIGHT_DRAG ? 3 : 1;
        zoom((positions.endPosition.y - positions.startPosition.y) * metersPerUnit * dragSpeed);
      }
      zoomInput.reset();
    }) : null;
    const outerRing = v.container.querySelector<SVGPathElement>(".compass-outer-ring svg path");
    if (outerRing) {
      // The plugin's default ring path starts with the N; overlay only that subpath.
      const north = outerRing.cloneNode(false) as SVGPathElement;
      north.setAttribute("d", outerRing.getAttribute("d")!.split(/z/i)[0] + "z");
      north.style.fill = "var(--accent)";
      north.style.stroke = "#172333";
      north.style.strokeWidth = "1.5";
      north.style.paintOrder = "stroke";
      outerRing.parentNode!.appendChild(north);
    }
    v.scene.globe.baseColor = Color.fromCssColorString("#173343");
    v.scene.globe.depthTestAgainstTerrain = true;
    eventPoints.current = v.scene.primitives.add(
      new PointPrimitiveCollection(),
    );
    stationPoints.current = v.scene.primitives.add(new BillboardCollection());
    const occluder = new EllipsoidalOccluder(v.scene.globe.ellipsoid);
    const removeSurfaceVisibility = v.scene.preRender.addEventListener(() => {
      occluder.cameraPosition = v.camera.positionWC;
      const occlude = v.scene.globe.translucency.frontFaceAlpha === 1 && !v.scene.cameraUnderground;
      for (const marker of surfaceMarkers.current) {
        marker.show = !occlude || occluder.isPointVisible(marker.position);
      }
    });
    let wasUnderground = false;
    const removeUndergroundVisibility = v.scene.postRender.addEventListener(() => {
      const belowSurface = !preview && v.scene.cameraUnderground;
      if (belowSurface !== wasUnderground) {
        wasUnderground = belowSurface;
        setUnderground(belowSurface);
        setSurfaceEvents(!belowSurface);
      }
    });
    const events = new ScreenSpaceEventHandler(v.scene.canvas);
    let mousePosition: Cartesian2 | undefined;
    const updateReadout = () => {
      if (cameraDepth.current) {
        cameraDepth.current.textContent = `${(-v.camera.positionCartographic.height / 1000).toFixed(2)} km`;
      }
      if (!mouseCoordinates.current) return;
      const point = mousePosition && v.camera.pickEllipsoid(mousePosition, v.scene.globe.ellipsoid);
      const position = point && Cartographic.fromCartesian(point);
      mouseCoordinates.current.textContent = position
        ? `Lat ${CesiumMath.toDegrees(position.latitude).toFixed(4)}° · Lon ${CesiumMath.toDegrees(position.longitude).toFixed(4)}°`
        : "Lat — · Lon —";
    };
    if (!preview) {
      events.setInputAction((event: { endPosition: Cartesian2 }) => {
        mousePosition = Cartesian2.clone(event.endPosition, mousePosition);
        updateReadout();
      }, ScreenSpaceEventType.MOUSE_MOVE);
    }
    const clearCoordinates = () => {
      mousePosition = undefined;
      updateReadout();
    };
    v.scene.canvas.addEventListener("mouseleave", clearCoordinates);
    const removeReadout = preview ? null : v.scene.postRender.addEventListener(updateReadout);
    events.setInputAction((event: { position: Cartesian2 }) => {
      const hit = v.scene.pick(event.position);
      setSelected(
        hit?.id?.kind === "earthquake" || hit?.id?.kind === "station"
          ? hit.id.data
          : null,
      );
    }, ScreenSpaceEventType.LEFT_CLICK);
    const resize = new ResizeObserver(() => {
      v.resize();
      v.scene.requestRender();
    });
    resize.observe(host.current!);
    setReady(true);
    return () => {
      setReady(false);
      resize.disconnect();
      events.destroy();
      v.scene.canvas.removeEventListener("mouseleave", clearCoordinates);
      removeReadout?.();
      removeSurfaceVisibility();
      removeUndergroundVisibility();
      surfaceMarkers.current = [];
      removeZoom?.();
      zoomInput?.destroy();
      navigation?.destroy();
      viewer.current = null;
      v.destroy();
    };
  }, []);

  useEffect(() => {
    const main = viewer.current;
    if (preview || !ready || !underground || !main || !minimapHost.current) return;
    let mini: Viewer;
    try {
      mini = new Viewer(minimapHost.current, {
        baseLayer: false,
        terrainProvider: new EllipsoidTerrainProvider(),
        sceneMode: SceneMode.SCENE2D,
        animation: false,
        timeline: false,
        baseLayerPicker: false,
        geocoder: false,
        homeButton: false,
        sceneModePicker: false,
        navigationHelpButton: false,
        fullscreenButton: false,
        infoBox: false,
        selectionIndicator: false,
        requestRenderMode: true,
      });
    } catch (problem) {
      setError(`Orientation map could not start: ${String(problem)}`);
      return;
    }
    minimap.current = mini;
    mini.scene.screenSpaceCameraController.enableInputs = false;
    const container = minimapHost.current;
    const onWheel = (event: WheelEvent) => {
      event.preventDefault();
      event.stopPropagation();
      zoomMinimap(Math.exp(Math.max(-1, Math.min(1, event.deltaY * 0.002))));
    };
    container.addEventListener("wheel", onWheel, { passive: false });
    const provider = basemaps[basemap];
    const imagery = new UrlTemplateImageryProvider({
      url: provider.url,
      credit: provider.credit,
      maximumLevel: provider.max,
    });
    const removeError = imagery.errorEvent.addEventListener(() =>
      setError("Orientation map tiles could not be loaded. Check the connection or choose another basemap."),
    );
    mini.imageryLayers.addImageryProvider(imagery);
    let longitude: number | undefined, latitude: number | undefined;
    const syncCamera = () => {
      const position = main.camera.positionCartographic;
      if (position.longitude !== longitude || position.latitude !== latitude) {
        longitude = position.longitude;
        latitude = position.latitude;
        // In 2D the destination height sets the map width; preserve the user's zoom while following.
        mini.camera.setView({
          destination: Cartesian3.fromRadians(longitude, latitude, minimapWidth.current),
        });
        mini.scene.requestRender();
      }
      if (cameraArrow.current) {
        cameraArrow.current.style.transform = `rotate(${main.camera.heading}rad)`;
      }
      const pitch = CesiumMath.toDegrees(main.camera.pitch);
      if (pitchArrow.current) {
        // SVG's vertical axis points down; negate pitch so upward views point up.
        pitchArrow.current.setAttribute("transform", `rotate(${-pitch} 24 24)`);
      }
      if (pitchLabel.current) {
        pitchLabel.current.textContent = `Pitch ${Math.round(pitch)}°`;
      }
    };
    syncCamera();
    const removeSync = main.scene.postRender.addEventListener(syncCamera);
    const resize = new ResizeObserver(() => {
      mini.resize();
      longitude = undefined;
      syncCamera();
      mini.scene.requestRender();
    });
    resize.observe(minimapHost.current);
    return () => {
      resize.disconnect();
      removeSync();
      removeError();
      container.removeEventListener("wheel", onWheel);
      minimap.current = null;
      mini.destroy();
    };
  }, [preview, ready, underground, basemap]);

  useEffect(() => {
    if (preview) return;
    let active = true;
    async function listSessions() {
      try {
        const available = await api<StreamingSession[]>("/streaming");
        if (active) {
          setSessions(available);
          setSource((value) =>
            !value.includes("/") || available.some((session) => sessionSource(session) === value) ? value : "gamma",
          );
        }
      } catch {
        // Keep the last known list while the workspace reconnects.
      }
    }
    void listSessions();
    const timer = setInterval(listSessions, 10000);
    return () => {
      active = false;
      clearInterval(timer);
    };
  }, [preview]);

  useEffect(() => {
    if (preview) return;
    let active = true;
    let nextPoll: ReturnType<typeof setTimeout> | undefined;
    let previous = "";
    const streaming = source.includes("/");
    setLoading(true);
    setSelected(null);
    setCatalog({ events: [], stations: [] });
    async function load() {
      try {
        const data = await api<Catalog>(streaming ? `/streaming/${source}` : `/catalogs/${source}`);
        if (active) {
          const signature = JSON.stringify(data);
          if (signature !== previous) {
            previous = signature;
            setCatalog(data);
            setSelected((value) =>
              value && "depth_km" in value ? data.events.find((event) => event.id === value.id) ?? null : value,
            );
          }
          setError("");
        }
      } catch (e) {
        if (active) setError(e instanceof Error ? e.message : String(e));
      } finally {
        if (active) {
          setLoading(false);
          if (streaming) nextPoll = setTimeout(load, 2000);
        }
      }
    }
    void load();
    return () => {
      active = false;
      clearTimeout(nextPoll);
    };
  }, [source, revision, preview, refresh]);

  useEffect(() => {
    if (!viewer.current || !ready) return;
    const v = viewer.current,
      provider = basemaps[basemap];
    v.imageryLayers.removeAll();
    const imagery = new UrlTemplateImageryProvider({
      url: provider.url,
      credit: provider.credit,
      maximumLevel: provider.max,
    });
    const removeError = imagery.errorEvent.addEventListener(() =>
      setError(
        "Basemap tiles could not be loaded. Check the connection or choose another basemap.",
      ),
    );
    v.imageryLayers.addImageryProvider(imagery);
    v.scene.requestRender();
    return removeError;
  }, [ready, basemap]);

  useEffect(() => {
    const v = viewer.current;
    if (!v || !ready || preview) return;
    let active = true;
    let removeError: (() => void) | undefined;
    setTerrainError("");
    if (!terrainEnabled || !terrainToken) {
      v.terrainProvider = new EllipsoidTerrainProvider();
      setTerrainLoading(false);
      v.scene.requestRender();
      return;
    }
    setTerrainLoading(true);
    IonResource.fromAssetId(1, { accessToken: terrainToken })
      .then((resource) => CesiumTerrainProvider.fromUrl(resource))
      .then((provider) => {
        if (!active || v.isDestroyed()) return;
        removeError = provider.errorEvent.addEventListener(() =>
          setTerrainError("Some terrain tiles could not load. Check your connection and Cesium ion access."));
        v.terrainProvider = provider;
        v.scene.requestRender();
      })
      .catch(() => {
        if (active) setTerrainError("3D terrain could not load. Check your connection and Cesium ion access; switch off and on to retry.");
      })
      .finally(() => {
        if (active) setTerrainLoading(false);
      });
    return () => {
      active = false;
      removeError?.();
    };
  }, [ready, preview, terrainEnabled]);

  useEffect(() => {
    const v = viewer.current;
    if (!v || !ready) return;
    v.scene.globe.depthTestAgainstTerrain = !surfaceEvents;
    v.scene.globe.translucency.enabled = !preview;
    v.scene.globe.translucency.frontFaceAlpha = opacity;
    v.scene.globe.translucency.backFaceAlpha = opacity;
    v.scene.screenSpaceCameraController.enableCollisionDetection =
      preview;
    v.scene.requestRender();
  }, [ready, opacity, preview, surfaceEvents]);

  useEffect(() => {
    const v = viewer.current;
    if (!v || !ready || !validBounds) return;
    const existing = v.entities.getById("bounds");
    if (existing) v.entities.remove(existing);
    const rectangle = Rectangle.fromDegrees(
      geo.minlongitude,
      geo.minlatitude,
      geo.maxlongitude,
      geo.maxlatitude,
    );
    v.entities.add({
      id: "bounds",
      rectangle: preview ? { coordinates: rectangle, material: boundsFill } : undefined,
      polyline: preview ? undefined : {
        positions: Cartesian3.fromDegreesArray([
          geo.minlongitude,
          geo.minlatitude,
          geo.maxlongitude,
          geo.minlatitude,
          geo.maxlongitude,
          geo.maxlatitude,
          geo.minlongitude,
          geo.maxlatitude,
          geo.minlongitude,
          geo.minlatitude,
        ]),
        width: 2,
        material: Color.fromCssColorString("#4e9fff"),
        arcType: ArcType.GEODESIC,
      },
    });
    if (geoKey !== drawnBoundsKey.current) {
      v.camera.setView({ destination: rectangle });
    }
    drawnBoundsKey.current = null;
    v.scene.requestRender();
  }, [ready, geoKey, validBounds, preview]);

  useEffect(() => {
    const v = viewer.current;
    if (!v || !ready || preview || !validBounds || !depthGrid || surfaceEvents) return;
    const entities: Entity[] = [];
    const deepest = catalog.events.reduce((depth, event) =>
      event.depth_km !== null && Number.isFinite(event.depth_km) &&
        event.latitude >= geo.minlatitude && event.latitude <= geo.maxlatitude &&
        event.longitude >= geo.minlongitude && event.longitude <= geo.maxlongitude
        ? Math.max(depth, event.depth_km) : depth, 0);
    const bottom = (Math.floor(deepest / gridStep) + 1) * gridStep;
    const corners = [
      [geo.minlongitude, geo.minlatitude],
      [geo.maxlongitude, geo.minlatitude],
      [geo.maxlongitude, geo.maxlatitude],
      [geo.minlongitude, geo.maxlatitude],
    ];
    const color = Color.fromCssColorString("#94b8d1").withAlpha(gridOpacity);
    function line(from: number[], to: number[], depth: number, width = 1) {
      const positions = Array.from({ length: 65 }, (_, i) =>
        Cartesian3.fromDegrees(
          from[0] + (to[0] - from[0]) * i / 64,
          from[1] + (to[1] - from[1]) * i / 64,
          offset - depth * 1000,
        ));
      entities.push(v!.entities.add({
        polyline: { positions, width, material: color, arcType: ArcType.NONE },
      }));
    }
    for (let depth = 0; depth <= bottom; depth += gridStep) {
      line(corners[1], corners[2], depth, depth === 0 || depth === bottom ? 2 : 1);
      line(corners[2], corners[3], depth, depth === 0 || depth === bottom ? 2 : 1);
      [corners[1], corners[3]].forEach(([longitude, latitude], i) => {
        const label = v.entities.add({
          show: v.scene.cameraUnderground && gridOpacity > 0,
          position: Cartesian3.fromDegrees(longitude, latitude, offset - depth * 1000),
          label: {
            text: `${depth} km`,
            font: "13px sans-serif",
            fillColor: Color.WHITE,
            showBackground: true,
            backgroundColor: Color.fromCssColorString("#102336").withAlpha(0.85),
            pixelOffset: new Cartesian2(i === 0 ? 28 : -28, 0),
          },
        });
        entities.push(label);
        depthLabelsEntities.current.push(label);
      });
    }
    line(corners[0], corners[1], bottom, 2);
    line(corners[3], corners[0], bottom, 2);
    corners.slice(1).forEach(([longitude, latitude]) => {
      entities.push(v.entities.add({
        polyline: {
          positions: [0, bottom].map((depth) =>
            Cartesian3.fromDegrees(longitude, latitude, offset - depth * 1000)),
          width: 2,
          material: color,
          arcType: ArcType.NONE,
        },
      }));
    });
    for (let i = 1; i < 5; i++) {
      const longitude = geo.minlongitude + (geo.maxlongitude - geo.minlongitude) * i / 5;
      const latitude = geo.minlatitude + (geo.maxlatitude - geo.minlatitude) * i / 5;
      line([longitude, geo.minlatitude], [longitude, geo.maxlatitude], bottom);
      line([geo.minlongitude, latitude], [geo.maxlongitude, latitude], bottom);
    }
    v.scene.requestRender();
    return () => {
      depthLabelsEntities.current = [];
      if (v.isDestroyed()) return;
      entities.forEach((entity) => v.entities.remove(entity));
      v.scene.requestRender();
    };
  }, [ready, preview, geoKey, validBounds, catalog, offset, depthGrid, gridStep, gridOpacity, surfaceEvents]);

  useEffect(() => {
    const v = viewer.current;
    if (!v || !ready) return;
    depthLabelsEntities.current.forEach((label) => {
      label.show = underground && gridOpacity > 0;
    });
    v.scene.requestRender();
  }, [ready, underground, gridOpacity]);

  useEffect(() => {
    const v = viewer.current;
    if (!v || !ready) return;
    const points = eventPoints.current!,
      stations = stationPoints.current!;
    points.removeAll();
    stations.removeAll();
    surfaceMarkers.current = [];
    catalog.events.forEach((eq) => {
      if (
        eq.depth_km === null ||
        !Number.isFinite(eq.depth_km) ||
        !Number.isFinite(eq.latitude) ||
        !Number.isFinite(eq.longitude)
      )
        return;
      const index = [5, 10, 15, 25, 40].findIndex((b) => eq.depth_km! < b);
      if (!visibleDepths[index < 0 ? 5 : index]) return;
      const height = surfaceEvents ? 0 : offset - eq.depth_km * 1000;
      const point = points.add({
        position: Cartesian3.fromDegrees(
          eq.longitude,
          eq.latitude,
          height,
        ),
        color: Color.fromCssColorString(colors[index < 0 ? 5 : index]),
        // Surface symbols must not be clipped; preRender handles opaque-globe occlusion.
        disableDepthTestDistance: height >= 0 ? Number.POSITIVE_INFINITY : 0,
        id: { kind: "earthquake", data: eq },
      });
      if (height >= 0) surfaceMarkers.current.push(point);
    });
    const image = `data:image/svg+xml,${encodeURIComponent(`<svg xmlns="http://www.w3.org/2000/svg" width="20" height="20"><path d="M10 2L18 17H2Z" fill="${stationColor}" stroke="#e0e9f0" stroke-width="1.3"/></svg>`)}`;
    catalog.stations.forEach((sta) => {
      if (!Number.isFinite(sta.latitude) || !Number.isFinite(sta.longitude))
        return;
      const height = sta.elevation ?? 0;
      const station = stations.add({
        position: Cartesian3.fromDegrees(
          sta.longitude,
          sta.latitude,
          height,
        ),
        image,
        width: 18,
        height: 18,
        disableDepthTestDistance: height >= 0 ? Number.POSITIVE_INFINITY : 0,
        scaleByDistance: new NearFarScalar(1000, 1.2, 10000000, 0.6),
        id: { kind: "station", data: sta },
      });
      if (height >= 0) surfaceMarkers.current.push(station);
    });
    localStorage.setItem("seimlai-depth-colors", JSON.stringify(colors));
    v.scene.requestRender();
  }, [ready, catalog, colors, stationColor, offset, surfaceEvents, visibleDepths]);

  useEffect(() => {
    const v = viewer.current,
      points = eventPoints.current;
    if (!v || !ready || !points) return;
    for (let i = 0; i < points.length; i++) {
      const point = points.get(i);
      const event = point.id.data as Earthquake;
      const magnitude = event.magnitude;
      const band = depthBand(event.depth_km!);
      const highlighted = hoveredDepth === band;
      const color = Color.fromCssColorString(colors[band]);
      point.color = color.withAlpha(hoveredDepth === null || highlighted ? 1 : 0.25);
      point.outlineColor = highlighted ? Color.WHITE : point.color.darken(0.35, new Color());
      point.outlineWidth = highlighted ? 2 : 0.5;
      point.pixelSize =
        (magnitude === null ? 4 : Math.max(3, Math.min(12, magnitude * 2))) * pointScale * (highlighted ? 1.5 : 1);
    }
    v.scene.requestRender();
  }, [ready, catalog, colors, stationColor, offset, surfaceEvents, visibleDepths, pointScale, hoveredDepth]);


  useEffect(() => {
    const v = viewer.current;
    if (!v || !drawing) return;
    const handler = new ScreenSpaceEventHandler(v.scene.canvas);
    let draftBounds: Rectangle | undefined;
    const draftRectangle = v.entities.add({
      rectangle: {
        coordinates: new CallbackProperty(() => draftBounds, false),
        material: boundsFill,
      },
    });
    let first: Cartographic | undefined;
    let cornerMarker: Entity | undefined;
    const pickCorner = (position: Cartesian2) =>
      v.camera.pickEllipsoid(position, v.scene.globe.ellipsoid);
    const rectangleTo = (point: Cartesian3) => {
      if (!first) return;
      const corner = Cartographic.fromCartesian(point);
      const west = Math.min(first.longitude, corner.longitude);
      const south = Math.min(first.latitude, corner.latitude);
      const east = Math.max(first.longitude, corner.longitude);
      const north = Math.max(first.latitude, corner.latitude);
      if (west === east || south === north) return;
      return new Rectangle(west, south, east, north);
    };
    handler.setInputAction((event: { endPosition: Cartesian2 }) => {
      if (!first) return;
      const point = pickCorner(event.endPosition);
      if (!point) return;
      draftBounds = rectangleTo(point);
      v.scene.requestRender();
    }, ScreenSpaceEventType.MOUSE_MOVE);
    handler.setInputAction((event: { position: Cartesian2 }) => {
      const point = pickCorner(event.position);
      if (!point) return;
      if (!first) {
        first = Cartographic.fromCartesian(point);
        const existing = v.entities.getById("bounds");
        if (existing) existing.show = false;
        cornerMarker = v.entities.add({
          position: point,
          point: {
            color: Color.WHITE,
            outlineColor: Color.fromCssColorString("#155e75"),
            outlineWidth: 2,
            pixelSize: 9,
            disableDepthTestDistance: Number.POSITIVE_INFINITY,
          },
        });
        setAnchored(true);
        v.scene.requestRender();
        return;
      }
      const rectangle = rectangleTo(point);
      if (!rectangle) return;
      const bounds = {
        minlatitude: CesiumMath.toDegrees(rectangle.south),
        maxlatitude: CesiumMath.toDegrees(rectangle.north),
        minlongitude: CesiumMath.toDegrees(rectangle.west),
        maxlongitude: CesiumMath.toDegrees(rectangle.east),
      };
      drawnBoundsKey.current = JSON.stringify(bounds);
      onBoundsRef.current?.(bounds);
      setDrawing(false);
      setAnchored(false);
    }, ScreenSpaceEventType.LEFT_CLICK);
    return () => {
      handler.destroy();
      if (v.isDestroyed()) return;
      v.entities.remove(draftRectangle);
      if (cornerMarker) v.entities.remove(cornerMarker);
      const existing = v.entities.getById("bounds");
      if (existing) existing.show = true;
      v.scene.requestRender();
    };
  }, [drawing]);

  async function reload() {
    setLoading(true);
    try {
      await api("/catalogs/refresh", "POST");
      setRefresh((x) => x + 1);
    } catch (e) {
      setError(String(e));
      setLoading(false);
    }
  }
  return (
    <section
      className={`seismic-map ${preview ? "map-preview" : ""} ${!preview && underground ? "has-underground-map" : ""}`}
      aria-label={preview ? "Geographic bounds preview" : "Live 3D seismic map"}
    >
      <div ref={host} className="cesium-host" style={{ cursor: drawing ? "crosshair" : undefined }} />
      {!preview && underground && (
        <aside className="map-overlay underground-map" aria-label="Camera position and viewing direction on the surface">
          <div className="underground-map-title">
            <span>Camera · surface view</span>
            <div style={{ display: "flex", gap: 4 }}>
              <button type="button" aria-label="Zoom out orientation map" title="Zoom out" onClick={() => zoomMinimap(2)}>−</button>
              <button type="button" aria-label="Zoom in orientation map" title="Zoom in" onClick={() => zoomMinimap(0.5)}>+</button>
            </div>
          </div>
          <div className="underground-map-body">
            <div ref={minimapHost} className="cesium-host" />
            <div className="map-overlay" title="Camera pitch: 0° horizontal, −90° down, +90° up" style={{ position: "absolute", top: 6, left: 6, padding: "4px 6px", pointerEvents: "none", textAlign: "center" }}>
              <span ref={pitchLabel}>Pitch</span>
              <svg width="48" height="48" viewBox="0 0 48 48" aria-hidden="true" style={{ display: "block", margin: "0 auto" }}>
                <path d="M2 24H46" stroke="currentColor" strokeDasharray="3 3" opacity="0.5" />
                <g ref={pitchArrow} fill="none" stroke="var(--accent)" strokeWidth="2">
                  <path d="M24 24H44M39 20L44 24L39 28" />
                </g>
                <circle cx="24" cy="24" r="3" fill="var(--accent)" />
              </svg>
            </div>
            <div className="underground-camera" aria-hidden="true">
              <svg ref={cameraArrow} width="44" height="44" viewBox="0 0 44 44">
                <path d="M22 3L12 18H32Z" fill="#38bdf8" stroke="#102336" strokeWidth="2" />
              </svg>
              <span />
            </div>
          </div>
        </aside>
      )}
      <div className="map-top">
        <div className="map-overlay map-toolbar">
          {!preview && (
            <>
              <span className="map-symbol">◎</span>
              <select
                aria-label="Earthquake catalog"
                value={source}
                onChange={(e) => setSource(e.target.value)}
              >
                <option value="gamma">GaMMA</option>
                <option value="hypoellipse">HypoEllipse</option>
                <option value="hypodd">HypoDD</option>
                {sessions.map((session) => (
                  <option key={sessionSource(session)} value={sessionSource(session)}>
                    {session.mode === "realtime" ? "Realtime" : "Replay"} · {session.name}
                  </option>
                ))}
              </select>
            </>
          )}
          <select
            aria-label="Basemap"
            value={basemap}
            onChange={(e) =>
              setBasemap(e.target.value as keyof typeof basemaps)
            }
          >
            {Object.entries(basemaps).map(([key, map]) => (
              <option key={key} value={key}>
                {map.label}
              </option>
            ))}
          </select>
          <button onClick={fit} disabled={!ready || !validBounds} aria-label="Center on study area" title="Center on study area">
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" aria-hidden="true" style={{ display: "block" }}>
              <circle cx="12" cy="12" r="7" />
              <circle cx="12" cy="12" r="2" />
              <path d="M12 2v3m0 14v3M2 12h3m14 0h3" />
            </svg>
          </button>
          {!preview && <button onClick={depthView} disabled={!ready || surfaceEvents || !catalog.events.length}>Depth view</button>}
          {preview ? (
            <button
              disabled={!ready}
              onClick={() => {
                setDrawing((x) => !x);
                setAnchored(false);
              }}
            >
              {drawing ? "Cancel selection" : "Draw bounds"}
            </button>
          ) : (
            <button onClick={reload} disabled={loading}>
              ↻ Refresh
            </button>
          )}
        </div>
        {!preview && (
          <div className="map-summary">
            <div className="map-overlay map-counts">
              {loading
                ? "Updating…"
                : `${catalog.stations.length} stations · ${catalog.events.length} events`}
            </div>
            <div className="map-overlay map-readout">
              <span title="Camera depth relative to the ellipsoid; negative values are above the surface">
                Depth <span ref={cameraDepth}>— km</span>
              </span>
              <span ref={mouseCoordinates} title="Mouse coordinates on the reference ellipsoid">Lat — · Lon —</span>
            </div>
          </div>
        )}
      </div>
      {drawing && (
        <div className="map-overlay draw-instructions" role="status" style={{ pointerEvents: "none" }}>
          {anchored
            ? "Move to the opposite corner, then click to confirm."
            : "Click the first corner of the study area."}
        </div>
      )}
      {!validBounds && (
        <div className="map-overlay map-error">
          Enter valid geographic bounds to preview the study area.
        </div>
      )}
      {error && (
        <div className="map-overlay map-error" role="alert">
          {error}
          <button aria-label="Dismiss map error" onClick={() => setError("")}>
            ×
          </button>
        </div>
      )}
      {!preview && (
        <>
          <style>{`
            .seismic-map .compass {
              top: 100px;
              left: 16px;
              right: auto;
            }
            .seismic-map .underground-map {
              right: 0;
              bottom: 0;
              width: 210px;
              border-radius: 12px 0 0 0;
            }
            .seismic-map .underground-map-body {
              height: 150px;
            }
            .seismic-map .map-legend {
              left: 50%;
              bottom: 24px;
              transform: translateX(-50%);
              width: max-content;
              justify-content: center;
            }
            .seismic-map.has-underground-map .map-legend {
              max-width: calc(100% - 560px);
            }
            .seismic-map .legend-depth-button {
              display: inline-flex;
              align-items: center;
              gap: 5px;
              padding: 4px;
              font-size: inherit;
              background: transparent;
              opacity: 1;
            }
            .seismic-map .legend-depth-button[aria-expanded="true"] {
              border-color: var(--accent);
            }
            .seismic-map .legend-options {
              position: absolute;
              bottom: calc(100% + 8px);
              left: 50%;
              transform: translateX(-50%);
              width: 270px;
              max-width: calc(100vw - 40px);
              max-height: min(440px, 55vh);
              overflow: auto;
              padding: 14px;
              z-index: 3;
            }
            .seismic-map .legend-options-heading {
              display: flex;
              justify-content: space-between;
              align-items: center;
            }
            .seismic-map .legend-options > button {
              margin: 5px 4px 5px 0;
              padding: 6px 8px;
              font-size: 10px;
            }
            .seismic-map .legend-options label {
              display: block;
              margin: 10px 0;
            }
            .seismic-map .legend-options p {
              font-size: 10px;
              line-height: 1.6;
              margin: 8px 0;
            }

            .seismic-map .map-summary {
              display: flex;
              align-items: start;
              justify-content: flex-end;
              gap: 5px;
            }
            .seismic-map .map-summary .map-readout {
              display: grid;
              gap: 5px;
              padding: 10px 12px;
              pointer-events: none;
              font-variant-numeric: tabular-nums;
            }
            .seismic-map .view-controls-drawer {
              position: absolute;
              top: 86px;
              right: 0;
              bottom: 24px;
              width: min(280px, calc(100% - 58px));
              z-index: 2;
            }
            .seismic-map .view-controls-drawer:not([open]) {
              width: 0;
            }
            .seismic-map .view-controls-toggle {
              position: absolute;
              top: 24px;
              right: 100%;
              padding: 16px 10px;
              border-radius: 10px 0 0 10px;
              writing-mode: vertical-rl;
              white-space: nowrap;
              cursor: pointer;
              list-style: none;
            }
            .seismic-map .view-controls-toggle::-webkit-details-marker {
              display: none;
            }
            .seismic-map .view-controls-drawer > .subsurface-controls {
              position: absolute;
              inset: 0;
              width: 100%;
              height: 100%;
              max-height: none;
              border-radius: 12px 0 0 12px;
              scrollbar-width: none;
            }
            .seismic-map .view-controls-drawer > .subsurface-controls::-webkit-scrollbar {
              display: none;
            }
            @media (max-width: 900px) {
              .seismic-map .underground-map {
                width: 170px;
              }
              .seismic-map .underground-map-body {
                height: 120px;
              }
              .seismic-map.has-underground-map .map-legend {
                max-width: calc(100% - 18px);
              }
            }
            @media (max-width: 760px) {
              .seismic-map .view-controls-drawer {
                top: 100px;
              }
            }
          `}</style>
          <details className="view-controls-drawer">
            <summary className="map-overlay view-controls-toggle">View controls</summary>
            <aside className="map-overlay subsurface-controls" aria-label="View controls">
              <span className="eyebrow">VIEW CONTROLS</span>
              <details open>
                <summary>General</summary>
                <label className="inline-field">
                  <input type="checkbox" checked={terrainEnabled} disabled={!terrainToken}
                    onChange={(e) => setTerrainEnabled(e.target.checked)} />
                  3D terrain · Cesium
                </label>
                {!terrainToken && <p className="map-hint">3D terrain requires Cesium ion access to be configured.</p>}
                {terrainLoading && <p role="status">Loading 3D terrain…</p>}
                {terrainError && <p role="alert">{terrainError}</p>}
                <label className="inline-field">
                  <input
                    type="checkbox"
                    checked={surfaceEvents}
                    onChange={(e) => setSurfaceEvents(e.target.checked)}
                  />{" "}
                  Project events to surface (0 km)
                </label>
                <label>
                  Surface opacity <span>{Math.round(opacity * 100)}%</span>
                  <input
                    aria-label="Surface opacity"
                    type="range"
                    min="0"
                    max="1"
                    step="0.01"
                    value={opacity}
                    onChange={(e) => setOpacity(Number(e.target.value))}
                  />
                </label>
                <label>
                  Event size <span>{pointScale.toFixed(2)}×</span>
                  <input
                    aria-label="Event point size"
                    type="range"
                    min="0.5"
                    max="3"
                    step="0.25"
                    value={pointScale}
                    onChange={(e) => setPointScale(Number(e.target.value))}
                  />
                </label>
              </details>
              <details open>
                <summary>Legend</summary>
                {colors.map((c, i) => (
                  <div className="color-field" key={i}>
                    <label className="inline-field" style={{ margin: 0 }}>
                      <input
                        type="checkbox"
                        aria-label={`Show events at depth ${depthLabels[i]} km`}
                        checked={visibleDepths[i]}
                        onChange={(e) => {
                          const checked = e.target.checked;
                          setVisibleDepths((previous) =>
                            previous.map((visible, j) => (i === j ? checked : visible)),
                          );
                        }}
                      />
                      {depthLabels[i]} km
                    </label>
                    <input
                      type="color"
                      aria-label={`Depth color ${depthLabels[i]} km`}
                      value={c}
                      onChange={(e) =>
                        setColors((previous) =>
                          previous.map((v, j) => (i === j ? e.target.value : v)),
                        )
                      }
                    />
                  </div>
                ))}
                <label className="color-field">
                  Stations
                  <input
                    type="color"
                    value={stationColor}
                    onChange={(e) => setStationColor(e.target.value)}
                  />
                </label>
              </details>
              <details open>
                <summary>Underground view</summary>
                <label className="inline-field">
                  <input type="checkbox" checked={depthGrid} disabled={surfaceEvents}
                    onChange={(e) => setDepthGrid(e.target.checked)} />
                  Depth reference
                </label>
                <label>
                  Depth Reference opacity <span>{Math.round(gridOpacity * 100)}%</span>
                  <input aria-label="Depth reference opacity" type="range" min="0" max="1" step="0.05"
                    value={gridOpacity} disabled={!depthGrid || surfaceEvents}
                    onChange={(e) => setGridOpacity(Number(e.target.value))} />
                </label>
                <label>
                  Depth interval:
                  <select aria-label="Depth reference interval" value={gridStep} disabled={!depthGrid || surfaceEvents}
                    style={{ marginLeft: 12, padding: "4px 8px", fontSize: 10, width: 76 }}
                    onChange={(e) => setGridStep(Number(e.target.value))}>
                    <option value="5">5 km</option>
                    <option value="10">10 km</option>
                    <option value="20">20 km</option>
                  </select>
                </label>
                <label>
                  Catalog zero → ellipsoid (m)
                  <input
                    aria-label="Vertical datum offset in meters"
                    type="number"
                    value={offset}
                    disabled={surfaceEvents}
                    onChange={(e) => {
                      if (Number.isFinite(e.target.valueAsNumber))
                        setOffset(e.target.valueAsNumber);
                    }}
                  />
                </label>
                <p>
                  {surfaceEvents ? (
                    <>Events are projected to 0 km. Colors and details retain original catalog depths.</>
                  ) : (
                    <>Positive values raise the visualization of the events; negative values lowers them.
                      The values of the events stays unchanged.{" "}
                    </>
                  )}
                </p>
              </details>
              <p className="map-hint">
                Drag to pan · Wheel to zoom
                <br />
                Ctrl + drag to tilt · Click a point for details
              </p>
            </aside>
          </details>
          {!loading && !catalog.events.length && !error && (
            <div className="map-overlay empty-catalog">
              No events in this catalog yet. Run the pipeline or choose another
              catalog.
            </div>
          )}
          <div className="map-overlay map-legend">
            <strong>Depth · km</strong>
            {colors.map((c, i) => (
              <button type="button" key={i} className="legend-depth-button"
                aria-label={`Depth ${depthLabels[i]} km options`} aria-expanded={legendMenu === i}
                onMouseEnter={() => setHoveredDepth(i)} onMouseLeave={() => setHoveredDepth(null)}
                onFocus={() => setHoveredDepth(i)} onBlur={() => setHoveredDepth(null)}
                onClick={() => { setLegendMenu(legendMenu === i ? null : i) }}>
                <i style={{ backgroundColor: c }} />
                {depthLabels[i]}
              </button>
            ))}
            <span>
              <b style={{ color: stationColor }}>▲</b> Stations
            </span>
            {legendMenu !== null && <section className="map-overlay legend-options" aria-label="Depth band options"
              onKeyDown={(event) => { if (event.key === "Escape") setLegendMenu(null); }}>
              <div className="legend-options-heading"><strong>{depthLabels[legendMenu]} km</strong>
                <button type="button" aria-label="Close depth band options" onClick={() => setLegendMenu(null)}>×</button>
              </div>
              <label className="color-field">Change color
                <input type="color" aria-label="Change depth band color" value={colors[legendMenu]}
                  onChange={(event) => {
                    const color = event.target.value;
                    setColors((previous) => previous.map((value, i) => i === legendMenu ? color : value));
                  }} />
              </label>
              <button type="button" onClick={() => { setVisibleDepths(depthLabels.map((_, i) => i === legendMenu)); setSelected(null); }}>See only these</button>
              <button type="button" onClick={() => setVisibleDepths(depthLabels.map(() => true))}>Show all</button>
            </section>}
          </div>
          {selected && (
            <aside className="map-overlay point-details">
              <button
                className="close-details"
                aria-label="Close point details"
                onClick={() => setSelected(null)}
              >
                ×
              </button>
              {"depth_km" in selected ? (
                <>
                  <span className="eyebrow">
                    {selected.source.toUpperCase()} EVENT
                  </span>
                  <h3>#{selected.id}{selected.revision === undefined ? "" : ` · r${selected.revision}`}</h3>
                  <p>{selected.time_str || "Time unavailable"}</p>
                  <dl>
                    <dt>Depth</dt>
                    <dd>{selected.depth_km?.toFixed(2) ?? "—"} km</dd>
                    <dt>Magnitude</dt>
                    <dd>{selected.magnitude?.toFixed(1) ?? "—"}</dd>
                  </dl>
                </>
              ) : (
                <>
                  <span className="eyebrow">SEISMIC STATION</span>
                  <h3>
                    {selected.network}.{selected.station}
                  </h3>
                  <p>Elevation: {selected.elevation ?? "—"} m</p>
                </>
              )}
              <p>
                {selected.latitude.toFixed(4)}° N ·{" "}
                {selected.longitude.toFixed(4)}° E
              </p>
            </aside>
          )}
        </>
      )}
    </section>
  );
}
