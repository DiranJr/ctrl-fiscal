// Ícones do menu lateral: leitura do código (sem navegador). Um nome que não existe no <Icon> cai em silêncio no
// ícone "file"; por isso cada nome usado no menu precisa estar no conjunto de ícones do pacote de UI.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';

const ler = (rel: string) => readFileSync(new URL(rel, import.meta.url), 'utf8');
const layout = ler('../src/components/Layout.tsx');
const icones = ler('../../../packages/ui/src/components/Icon.tsx');
const disponiveis = new Set([...icones.matchAll(/^\s{2}([A-Za-z]+): '/gm)].map((m) => m[1]));
const itens = [...layout.matchAll(/\{ id: '([^']+)', label: '([^']+)', icon: '([^']+)' \}/g)]
  .map(([, id, label, icon]) => ({ id, label, icon }));

test('todo ícone do menu existe no conjunto de ícones (nenhum cai no padrão "file")', () => {
  assert.ok(itens.length >= 10, `itens do menu lidos: ${itens.length}`);
  for (const i of itens) assert.ok(disponiveis.has(i.icon), `${i.label}: ícone "${i.icon}" não existe`);
});

test('"Calculadora IBS/CBS" usa o ícone de calculadora e mantém o texto', () => {
  const calc = itens.find((i) => i.id === 'calculadora-rtc');
  assert.deepEqual(calc, { id: 'calculadora-rtc', label: 'Calculadora IBS/CBS', icon: 'calculator' });
  assert.ok(disponiveis.has('calculator'));
});
