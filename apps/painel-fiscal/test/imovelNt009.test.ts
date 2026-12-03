// NT 009: o grupo imovel passa a exigir o município (cMun, IBGE) e ganha os cIndOp 020202 e 020401. O painel lê,
// preserva e envia o código como informado (nunca deduzido de outro campo) e recusa valor fora de 7 dígitos.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import {
  applyGroups, CINDOP_IMOVEL, groupsFromIbs, isRealEstateRelevant, validateGroups,
} from '../src/components/IbsCbsGruposFields.tsx';

const base = { operation_indicator: '020101', cst: '000', class_code: '000001' };
const endereco = { postal_code: '68500000', street: 'Rua C', number: '30', district: 'Centro' };

test('cIndOp de imóveis inclui os novos códigos da NT 009', () => {
  assert.deepEqual(CINDOP_IMOVEL, ['020101', '020201', '020202', '020301', '020401']);
  assert.equal(isRealEstateRelevant('020401', '010101'), true);
});

test('município do imóvel é lido, preservado e enviado', () => {
  const ibs = { ...base, real_estate: { municipality_code: '1505536', address: endereco } };
  const g = groupsFromIbs(ibs as never);
  assert.equal(g.real_estate.municipality_code, '1505536');
  assert.deepEqual(validateGroups(g), {});
  const out = applyGroups(base as never, g);
  assert.equal(out.real_estate?.municipality_code, '1505536');
});

test('imóvel sem município (ou com código inválido) é recusado no formulário', () => {
  const g = groupsFromIbs({ ...base, real_estate: { address: endereco } } as never);
  assert.equal(g.real_estate.municipality_code, '');
  const erros = Object.keys(validateGroups(g));
  assert.ok(erros.some((k) => k.endsWith('real_estate.municipality_code')), erros.join(','));
  g.real_estate.municipality_code = '15055';
  assert.ok(Object.keys(validateGroups(g)).some((k) => k.endsWith('real_estate.municipality_code')));
});
