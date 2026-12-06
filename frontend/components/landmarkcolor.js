/**
 * Colour of a landmark, derived only from its name: the same name gets the same
 * colour in every subject and session. Pure ES module (no DOM).
 */

// FNV-1a followed by a bit mixer, so that similar names (cas, casl, casu) land far apart.
function hashName(name) {
    let h = 0x811c9dc5;
    for (let i = 0; i < name.length; i++) h = Math.imul(h ^ name.charCodeAt(i), 0x01000193);
    h = Math.imul(h ^ (h >>> 16), 0x85ebca6b);
    h = Math.imul(h ^ (h >>> 13), 0xc2b2ae35);
    return (h ^ (h >>> 16)) >>> 0;
}

/** @returns {string} '#rrggbb', bright enough to read on the flat map and the 3D view */
export function colorFromName(name) {
    const h = hashName(String(name));
    const hue = h % 360;
    const sat = (65 + (h >>> 9) % 31) / 100;    // 0.65 – 0.95
    const lig = (50 + (h >>> 17) % 23) / 100;   // 0.50 – 0.72
    const channel = n => {
        const k = (n + hue / 30) % 12;
        const v = lig - sat * Math.min(lig, 1 - lig) * Math.max(-1, Math.min(k - 3, 9 - k, 1));
        return Math.round(v * 255).toString(16).padStart(2, '0');
    };
    return `#${channel(0)}${channel(8)}${channel(4)}`;
}
