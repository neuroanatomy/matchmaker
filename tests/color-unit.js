/**
 * color-unit.js — landmark colours are a function of the landmark name.
 * Run: node --test color-unit.js
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { colorFromName } from '../frontend/components/landmarkcolor.js';

test('same name, same colour; always #rrggbb', () => {
    for (const name of ['cs', 'sts', 'sulcus_1', '', 'é-ü']) {
        assert.match(colorFromName(name), /^#[0-9a-f]{6}$/);
        assert.equal(colorFromName(name), colorFromName(name));
    }
});

test('similar names get different colours', () => {
    const names = ['cas', 'casl', 'casu', 'asl', 'asu', 'insl', 'insu', 'sulcus_1', 'sulcus_2'];
    assert.equal(new Set(names.map(colorFromName)).size, names.length);
});
