/** Recolour the teal panels of the local car sprite, preserving shade, tyres and glass. */
export function recolour(pixels: Uint8ClampedArray, colour: string) {
  if (!/^#[a-f0-9]{6}$/i.test(colour)) return;
  const rgb = [1, 3, 5].map((i) => parseInt(colour.slice(i, i + 2), 16));
  for (let i = 0; i < pixels.length; i += 4) {
    const [r, g, b] = [pixels[i], pixels[i + 1], pixels[i + 2]];
    const chroma = Math.min(g, b) - r;
    if (!pixels[i + 3] || chroma < 18 || Math.abs(g - b) > 70) continue;
    const weight = Math.min(1, (chroma - 18) / 35);
    const shade = Math.min(1, (Math.max(g, b) - r) / 175);
    for (let c = 0; c < 3; c++) pixels[i + c] += weight * (r + rgb[c] * shade - pixels[i + c]);
  }
}
