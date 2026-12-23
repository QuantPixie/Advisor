// Offline orthographic render of one mountain. Its summit is the news the plan waits for, and
// assets/home.js draws three paths from there. Draw from back to front so nearer slopes cover
// distant ones. Keep all randomness local to reproduce the share cards.
import sharp from "sharp";

const width = 2880, height = 1800, size = width * height;

function exposure() {
  const light = new Float32Array(size);
  let seed = 94641;
  const random = () => (seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0) / 4294967296;
  const lattice = Float32Array.from({ length: 65536 }, () => 2 * random() - 1);
  const smooth = (x) => x * x * (3 - 2 * x);
  const mix = (a, b, u) => a + (b - a) * u;
  function noise(x, y) {
    let i = Math.floor(x),
      j = Math.floor(y);
    const a = smooth(x - i),
      b = smooth(y - j);
    const at = (x, y) => lattice[(x & 255) + ((y & 255) << 8)];
    return mix(mix(at(i, j), at(i + 1, j), a), mix(at(i, j + 1), at(i + 1, j + 1), a), b);
  }
  function relief(x, z) {
    let h = 0;
    for (let n = 0, weight = 1; n < 7; n++, weight *= 0.52) {
      h += (1 - Math.abs(noise(x, z))) * weight;
      [x, z] = [1.85 * x - 0.84 * z, 0.84 * x + 1.85 * z];
    }
    return h - 1.25;
  }
  function point(x, y, radius, energy) {
    const r = Math.ceil(radius);
    for (let j = Math.max(0, Math.floor(y) - r); j <= Math.min(height - 1, Math.floor(y) + r); j++) {
      for (let i = Math.max(0, Math.floor(x) - r); i <= Math.min(width - 1, Math.floor(x) + r); i++) {
        const v = 1 - ((x - i) ** 2 + (y - j) ** 2) / (radius * radius);
        if (v > 0) light[j * width + i] += energy * v * v;
      }
    }
  }
  const peak = (x, center, w) => Math.exp(-(((x - center) / w) ** 2));
  function landscape(x, z) {
    const fold = x + 0.025 * Math.sin(9 * z) + 0.1 * z + 0.015 * noise(x * 17, z * 6);
    const profile =
      0.12 +
      0.05 * x +
      0.12 * peak(fold, 0.36, 0.06) +
      0.2 * peak(fold, 0.475, 0.052) +
      0.36 * peak(fold, 0.578, 0.074) +
      0.15 * peak(fold, 0.675, 0.05) +
      0.07 * peak(fold, 0.8, 0.08);
    const mid = 0.12 + 0.24 * peak(x, 0.6, 0.075) + 0.1 * peak(x, 0.74, 0.1) + 0.03 * Math.sin(x * 23 + 0.45);
    const front = 0.06 + 0.12 * peak(x, 0.47, 0.1) + 0.12 * peak(x, 0.68, 0.12);
    const shape = Math.max(
      profile * peak(z, 0.01, 0.25),
      mid * peak(z, 0.34, 0.19),
      front * peak(z, 0.68, 0.19),
    );
    const jagged = relief(x * 10 + z * 2, z * 5.2);
    return shape * (1 + 0.32 * jagged) - 0.16 * z + 0.015 * noise(x * 26, z * 9);
  }

  const crest = new Float32Array(width).fill(height);
  const row = new Float32Array(width);
  const previous = new Float32Array(width);
  for (let slice = -100; slice <= 240; slice++) {
    const z = slice / 240;
    for (let i = 0; i < width; i++) row[i] = (1 - landscape(i / width, z)) * height;
    for (let i = 0; i < width; i++) {
      const x = i / width,
        y = row[i],
        dy = y - previous[i];
      const dx = (row[Math.min(width - 1, i + 3)] - row[Math.max(0, i - 3)]) / 6;
      crest[i] = Math.min(crest[i], y);
      const shade = Math.max(0.02, (1 - dx * 2) / Math.sqrt(1 + dx * dx + (dy / 6) ** 2));
      const power =
        (0.6 + 0.45 * noise(35 * x, z * 19)) * (0.18 + shade ** 1.6) * (0.7 + 0.4 * noise(x * 70, z * 57));
      if (dy > 0 && slice > -100) {
        for (let j = Math.max(0, Math.floor(previous[i])); j <= Math.min(height - 1, Math.floor(y)); j++) {
          light[j * width + i] = power * (0.018 + 0.065 * random());
        }
      }
      if (i % 6 === 0) {
        const radius = 2.0 + 0.8 * random() + 0.45 * z;
        point(i, y, radius, power * (0.22 + random() ** 2 * 1.6));
        if (random() < 0.006) point(i, y, 3.8, power * 3);
      }
      if (dy < 2 && dy > -1) point(i, y, 1.5, 0.75 * power);
      if (slice % 3 === 0) point(i, y, 1.2, 0.16 * power);
      if (random() < 0.13)
        point(i + random() * 8, y + (random() - 0.52) * 28, 1 + random(), power * random() * 0.55);
      previous[i] = y;
    }
  }
  for (let i = 0; i < width; i++) {
    for (let n = 0; n < 28; n++) {
      const dy = random() ** 2 * 180;
      point(
        i,
        crest[i] + dy + (random() - 0.42) * 24,
        1 + random() * 1.7,
        random() ** 3 * Math.exp(-dy / 32),
      );
    }
  }
  for (let i = 0; i < 65000; i++) {
    const x = random(),
      y = 1 - landscape(x, random() * 0.4 - 0.15) - random() ** 4 * 0.34;
    point(x * width, y * height, 1 + 1.6 * random(), random() ** 3 * 0.65);
  }
  return light;
}

// Map the illuminated particles to a deep blue slope with ice-white peaks.
// The dark background also lets the light theme reverse the luminance in CSS.
export async function terrain() {
  const light = exposure();
  const raw = { width, height, channels: 1 };
  const layer = Buffer.from(light.map((v) => Math.min(255, 255 * v)));
  const blur = (scale) => sharp(layer, { raw }).blur(scale).greyscale().raw().toBuffer();
  const [glow, mist] = await Promise.all([blur(7), blur(65)]);
  const rgb = Buffer.alloc(size * 3);
  for (let i = 0; i < size; i++) {
    const x = (i % width) / width,
      y = Math.floor(i / width) / height;
    // The ridge fades out on the right, where the three outcomes are laid over it.
    const fade =
      Math.min(1, Math.max(0.01, (x - 0.3) * 4.4 + (y - 0.78) * 3)) *
      Math.min(1, Math.max(0.05, 1 - (x - 0.585) * 4.6)) *
      Math.min(1, Math.max(0, (0.978 - y) * 6));
    const v = (light[i] + glow[i] / 170 + mist[i] / 200) * fade;
    const t = 1 - Math.exp(-v * 3.05);
    rgb[3 * i] = 244 * t ** 3.8;
    rgb[3 * i + 1] = 255 * t ** 1.52;
    rgb[3 * i + 2] = 255 * t ** 0.83;
  }
  return sharp(rgb, { raw: { width, height, channels: 3 } });
}
