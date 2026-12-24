# Brand assets

Geometry, placement and usage rules for the Aberration mark.

Aberration's mark consists of two opposing angular forms maintained in the repository master at `assets/brand/logo.svg`, alongside monochrome black/white SVGs, a theme-adaptive favicon and home-screen icons.

<img class="brand-reference" src="../assets/brand/logo-black.svg" width="96" height="96" alt="Aberration mark">

## Placement and color

- The web application, authentication screens and documentation header render the mark in solid black in light mode and solid white in dark mode, with an accessible label and at least a `44 × 44 px` hit target when used as a home link.
- Always render the full `64 × 64` `viewBox` (which includes built-in clear space), preserving aspect ratio and the interior gap between the two forms.
- Use solid black or solid white on a high-contrast background—never apply outlines, gradients, drop shadows or accent fills to the mark.

## Source and exports

The web app, published documentation and landing page all verify their exported brand assets from the single master via `python3 assets/brand/export.py --check`. See the [brand asset README](https://github.com/aberrated-systems/aberration/blob/main/assets/brand/README.md) for regeneration details.

Downloadable SVGs:

- [Black mark](../assets/brand/logo-black.svg)
- [White mark](../assets/brand/logo-white.svg)
- [Adaptive mark](../assets/brand/logo.svg)
- [Favicon](../assets/brand/favicon.svg)
