# Vendored libraries

home1b: this directory holds vendored libraries used by the Library viewer.
None of them are required for HOME to function — they're optional progressive
enhancements for specific artifact types.

## Required for 3D model viewing (.glb / .gltf)

Drop these files into this directory:

- `three.min.js` — three.js core, version r150 or later
- `GLTFLoader.js` — UMD build, same version
- `OrbitControls.js` — UMD build, same version

### How to obtain (any of these works)

**From your existing computer (no download needed):**
If you have a recent VS Code or Blender install, three.js may already be
on disk somewhere. Search for `three.min.js`.

**From the three.js GitHub release:**
Download `https://github.com/mrdoob/three.js/releases` (any r150+ release),
extract the zip, copy:
  - `build/three.min.js`
  - `examples/jsm/loaders/GLTFLoader.js` (and translate the ES module to UMD,
    or use the build/three.module.js path with import maps)
  - `examples/jsm/controls/OrbitControls.js`

**From npm on any internet-connected machine:**
```
npm install three
cp node_modules/three/build/three.min.js .
cp node_modules/three/examples/jsm/loaders/GLTFLoader.js .
cp node_modules/three/examples/jsm/controls/OrbitControls.js .
```

Once these files are in place, the Library's 3D viewer will render glb/gltf
artifacts in-browser with orbit controls.

## Sovereignty note

HOME never auto-downloads from CDNs. You decide when and how to install
third-party libraries. If three.js isn't on disk, the viewer shows a
"download original" link and the artifact's manifest data, but no
interactive 3D rendering.

This is the right trade-off: the operator's machine remains in their
exclusive control, and HOME continues to function for the 99% of artifacts
that don't need three.js.
