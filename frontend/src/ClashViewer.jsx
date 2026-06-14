import { useEffect, useRef } from 'react'
import * as THREE from 'three'
import { OrbitControls } from 'three/examples/jsm/controls/OrbitControls.js'

// Discipline tints for the ghost massing (faint context behind the red clashes).
const DISC_COLOR = {
  Structural: 0x4a6fa5,
  Architectural: 0x6b7280,
  MEP: 0x3a8f7a,
  Other: 0x55606b,
}
const SEV_COLOR = { high: 0xff4d4d, med: 0xff9d2e, low: 0xffd24a }

// Renders the model as a translucent box massing (one InstancedMesh) with each
// clash marked by a glowing box at the overlap location. Click a clash to select.
export default function ClashViewer({ analysis, selectedId, highlightIds, onSelect, autoRotate }) {
  const mountRef = useRef(null)
  const stateRef = useRef({})

  // ---- one-time scene build (when the analysis changes) ----
  useEffect(() => {
    const mount = mountRef.current
    if (!mount || !analysis?.elements) return

    const W = mount.clientWidth, H = mount.clientHeight
    const scene = new THREE.Scene()
    scene.background = new THREE.Color(0x0f1822)

    const elements = analysis.elements
    const bbox = analysis.bbox
    const center = new THREE.Vector3(
      (bbox.min[0] + bbox.max[0]) / 2,
      (bbox.min[1] + bbox.max[1]) / 2,
      (bbox.min[2] + bbox.max[2]) / 2,
    )
    const size = Math.max(
      bbox.max[0] - bbox.min[0],
      bbox.max[1] - bbox.min[1],
      bbox.max[2] - bbox.min[2],
      1,
    )

    // IFC is Z-up — tell the camera so orbiting feels natural.
    const camera = new THREE.PerspectiveCamera(45, W / H, size / 1000, size * 20)
    camera.up.set(0, 0, 1)
    camera.position.set(size * 0.9, -size * 1.1, size * 0.8)

    const renderer = new THREE.WebGLRenderer({ antialias: true })
    renderer.setPixelRatio(Math.min(devicePixelRatio, 2))
    renderer.setSize(W, H)
    mount.appendChild(renderer.domElement)

    scene.add(new THREE.AmbientLight(0xffffff, 0.7))
    const dir = new THREE.DirectionalLight(0xffffff, 0.8)
    dir.position.set(size, -size, size * 1.5)
    scene.add(dir)

    const controls = new OrbitControls(camera, renderer.domElement)
    controls.target.set(0, 0, 0)   // scene is recentred on origin below
    controls.enableDamping = true
    controls.autoRotate = !!autoRotate
    controls.autoRotateSpeed = 0.8

    const root = new THREE.Group()
    root.position.copy(center).multiplyScalar(-1)  // recentre model on origin
    scene.add(root)

    // ---- ghost massing: every element as a faint box (InstancedMesh) ----
    const gids = Object.keys(elements)
    const unit = new THREE.BoxGeometry(1, 1, 1)
    const ghostMat = new THREE.MeshLambertMaterial({ transparent: true, opacity: 0.16 })
    const inst = new THREE.InstancedMesh(unit, ghostMat, gids.length)
    const m = new THREE.Matrix4()
    const col = new THREE.Color()
    let gi = 0
    for (const gid of gids) {
      const e = elements[gid]
      const sx = Math.max(e.mx[0] - e.mn[0], 0.02)
      const sy = Math.max(e.mx[1] - e.mn[1], 0.02)
      const sz = Math.max(e.mx[2] - e.mn[2], 0.02)
      m.makeScale(sx, sy, sz)
      m.setPosition((e.mn[0] + e.mx[0]) / 2, (e.mn[1] + e.mx[1]) / 2, (e.mn[2] + e.mx[2]) / 2)
      inst.setMatrixAt(gi, m)
      inst.setColorAt(gi, col.setHex(DISC_COLOR[e.discipline] ?? DISC_COLOR.Other))
      gi++
    }
    inst.instanceMatrix.needsUpdate = true
    root.add(inst)

    // ---- clash markers: a glowing box at each clash overlap ----
    const markers = []
    const clashes = analysis.clashes || []
    for (const c of clashes) {
      const ea = elements[c.element_a.global_id]
      const eb = elements[c.element_b.global_id]
      // overlap box from the two AABBs (fallback to a small box at the location)
      let mn, mx
      if (ea && eb) {
        mn = [Math.max(ea.mn[0], eb.mn[0]), Math.max(ea.mn[1], eb.mn[1]), Math.max(ea.mn[2], eb.mn[2])]
        mx = [Math.min(ea.mx[0], eb.mx[0]), Math.min(ea.mx[1], eb.mx[1]), Math.min(ea.mx[2], eb.mx[2])]
      } else {
        const p = c.location
        mn = [p[0] - 0.2, p[1] - 0.2, p[2] - 0.2]
        mx = [p[0] + 0.2, p[1] + 0.2, p[2] + 0.2]
      }
      const sx = Math.max(mx[0] - mn[0], size * 0.012)
      const sy = Math.max(mx[1] - mn[1], size * 0.012)
      const sz = Math.max(mx[2] - mn[2], size * 0.012)
      const geo = new THREE.BoxGeometry(sx, sy, sz)
      const mat = new THREE.MeshBasicMaterial({
        color: SEV_COLOR[c.severity] ?? SEV_COLOR.low,
        transparent: true, opacity: 0.55, depthWrite: false,
      })
      const box = new THREE.Mesh(geo, mat)
      box.position.set((mn[0] + mx[0]) / 2, (mn[1] + mx[1]) / 2, (mn[2] + mx[2]) / 2)
      box.userData.clashId = c.id
      const edges = new THREE.LineSegments(
        new THREE.EdgesGeometry(geo),
        new THREE.LineBasicMaterial({ color: SEV_COLOR[c.severity] ?? SEV_COLOR.low }),
      )
      box.add(edges)
      root.add(box)
      markers.push(box)
    }

    // ---- interaction: click a marker to select its clash ----
    const ray = new THREE.Raycaster()
    const mouse = new THREE.Vector2()
    function onClick(ev) {
      const r = renderer.domElement.getBoundingClientRect()
      mouse.x = ((ev.clientX - r.left) / r.width) * 2 - 1
      mouse.y = -((ev.clientY - r.top) / r.height) * 2 + 1
      ray.setFromCamera(mouse, camera)
      const hit = ray.intersectObjects(markers, false)[0]
      if (hit && onSelect) onSelect(hit.object.userData.clashId)
    }
    renderer.domElement.addEventListener('click', onClick)

    let raf
    const clock = new THREE.Clock()
    function animate() {
      raf = requestAnimationFrame(animate)
      const t = clock.getElapsedTime()
      // gentle pulse on selected / highlighted markers
      const st = stateRef.current
      for (const box of markers) {
        const isSel = box.userData.clashId === st.selectedId
        const isHi = st.highlightIds?.has?.(box.userData.clashId)
        const base = isSel ? 0.85 : isHi ? 0.7 : 0.5
        box.material.opacity = base + (isSel || isHi ? 0.15 * Math.sin(t * 4) : 0)
        const s = isSel ? 1.25 : 1
        box.scale.setScalar(s)
      }
      controls.update()
      renderer.render(scene, camera)
    }
    animate()

    function onResize() {
      const w = mount.clientWidth, h = mount.clientHeight
      camera.aspect = w / h
      camera.updateProjectionMatrix()
      renderer.setSize(w, h)
    }
    window.addEventListener('resize', onResize)

    stateRef.current = { ...stateRef.current, controls, markers, camera, root, center, size }

    return () => {
      cancelAnimationFrame(raf)
      window.removeEventListener('resize', onResize)
      renderer.domElement.removeEventListener('click', onClick)
      controls.dispose()
      renderer.dispose()
      mount.removeChild(renderer.domElement)
    }
  }, [analysis])

  // ---- reactive updates (selection / highlight / autorotate) ----
  useEffect(() => {
    stateRef.current.selectedId = selectedId
    stateRef.current.highlightIds = new Set(highlightIds || [])
    if (stateRef.current.controls) stateRef.current.controls.autoRotate = !!autoRotate
  }, [selectedId, highlightIds, autoRotate])

  return <div ref={mountRef} className="w-full h-full" />
}
