# frontier-compass

<!-- szl:header v1 -->
<!-- Native identity: szl-brand@4309f6fce89179331b0b3ed8c99494e76c5be256; Orbit v2 icon. -->
<p>
  <a href="https://github.com/szl-holdings">
    <img src="https://raw.githubusercontent.com/szl-holdings/szl-brand/4309f6fce89179331b0b3ed8c99494e76c5be256/kit/logos/orbit-v2/suite/szl-icon-32.svg" alt="SZL Holdings — Orbit v2" width="32" height="32" />
  </a>
</p>

**Control before action. Evidence after.**

[Product](https://a-11-oy.com) · [Proof](https://a11oy.net) · [GitHub organization](https://github.com/szl-holdings)
<!-- /szl:header -->
Read-only nightly observer: claims, Lean reproduction, links, posture (moved from .github#776)

Also ships a read-only nightly AxiomMath watch (`tools/compass/axiom_watch.py`, workflow `.github/workflows/axiom-watch.yml`): HEAD vs pinned commits of the public AxiomMath Lean repositories plus a textual `sorry` / `native_decide` / `axiom` scan. It never builds Lean and publishes nothing; see `tools/compass/README.md`.

Estate on Hugging Face: models, datasets and Spaces are published under the [SZLHOLDINGS](https://huggingface.co/SZLHOLDINGS) org.

## Scope and data boundary

The repository is a read-only nightly observer for claims, Lean reproduction, links, and posture, and also ships a read-only nightly AxiomMath watch. Any non-clinical designation, patient-data or PHI restriction, or synthetic-only requirement is UNKNOWN because the excerpt does not state one.

## What this is NOT

- It is not write-capable: the observer and AxiomMath watch are described as read-only.
- The AxiomMath watch never builds Lean.
- The AxiomMath watch publishes nothing.
- The AxiomMath watch compares HEAD with pinned commits and performs a textual `sorry` / `native_decide` / `axiom` scan; broader verification capabilities are UNKNOWN.
