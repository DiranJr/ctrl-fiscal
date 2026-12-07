// Apuração assistida no painel: menu e abas por permissão, confirmação da raiz e textos que nunca escondem bloqueio.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { cargaParcial, formatarValorApuracao, motivoBloqueio } from '@ctrl-fiscal/api-client';
import {
  abasVisiveis, AVISO_CERTIFICADO, confirmacaoRaizOk, conferirCertificado, etapasConexao, formatarCnpj, motivoAcaoBloqueada, motivoNaoAtivar,
  motivoNaoConsultar, paValido, podeAdministrarCredencial, podePedirVinculo, podeVerApuracao, tipoEstabelecimento, tomConciliacao,
} from '../src/components/apuracao/regras.ts';

test('menu só aparece com alguma permissão da apuração', () => {
  assert.equal(podeVerApuracao(['view', 'admin', 'emit']), false);
  assert.equal(podeVerApuracao(null), false);
  assert.equal(podeVerApuracao(['apuracao_view']), true);
  assert.equal(podeVerApuracao(['apuracao_export']), true);
  // apuracao_guia sozinha não abre a tela (guias estão desabilitadas nesta versão)
  assert.equal(podeVerApuracao(['apuracao_guia']), false);
});

test('abas por permissão: exportar só com apuracao_export; dados exigem ver ou configurar', () => {
  assert.deepEqual(abasVisiveis(['apuracao_export']), ['exportar']);
  const ver = abasVisiveis(['apuracao_view']);
  assert.ok(ver.includes('cobertura') && ver.includes('conciliacao') && ver.includes('configuracao'));
  assert.ok(!ver.includes('exportar'));
  assert.ok(abasVisiveis(['apuracao_config', 'apuracao_export']).includes('exportar'));
  assert.deepEqual(abasVisiveis(['view']), []);
});

test('pedir vínculo exige admin E apuracao_config', () => {
  assert.equal(podePedirVinculo(['apuracao_config']), false);
  assert.equal(podePedirVinculo(['admin']), false);
  assert.equal(podePedirVinculo(['admin', 'apuracao_config']), true);
});

test('confirmação da raiz: exata, 8 caracteres, aceita pontuação e minúsculas (CNPJ alfanumérico)', () => {
  assert.equal(confirmacaoRaizOk('33.444.555', '33444555'), true);
  assert.equal(confirmacaoRaizOk('3344455', '33444555'), false);
  assert.equal(confirmacaoRaizOk('33444556', '33444555'), false);
  assert.equal(confirmacaoRaizOk('ab.cde.fgh', 'ABCDEFGH'), true);
});

test('consulta: sem permissão, com bloqueio ou sem cota mostra o motivo no lugar do botão', () => {
  const pronto = { bloqueios: [], pronto_para_consultar: true };
  assert.match(motivoNaoConsultar(pronto, ['apuracao_view'], 4)!, /Configurar apuração/);
  assert.equal(motivoNaoConsultar(pronto, ['apuracao_config'], 4), null);
  assert.match(motivoNaoConsultar(pronto, ['apuracao_config'], 0)!, /4 consultas de hoje/);
  const bloqueado = { bloqueios: [{ code: 'CONTRATO_NAO_CONFIRMADO', message: 'Contrato real não confirmado.', escopo: 'conector' }], pronto_para_consultar: false };
  assert.equal(motivoNaoConsultar(bloqueado, ['apuracao_config'], 4), 'Contrato real não confirmado.');
  assert.match(motivoNaoConsultar(undefined, ['apuracao_config'], 4)!, /indisponível/);
});

test('valores: não carregado é traço, nunca zero; carga parcial sem estado é parcial', () => {
  assert.equal(formatarValorApuracao(null), '—');
  assert.equal(formatarValorApuracao(undefined), '—');
  assert.equal(formatarValorApuracao('0.00'), '0,00');
  assert.equal(formatarValorApuracao('1234.5'), '1.234,50');
  assert.equal(cargaParcial(null), true);
  const apis = (p: boolean) => ({ cobertura: { apis: { debitos: { carga_parcial: p }, creditos: { carga_parcial: false } } } }) as never;
  assert.equal(cargaParcial(apis(true)), true);
  assert.equal(cargaParcial(apis(false)), false);
  assert.equal(motivoBloqueio({ bloqueios: [] }), null);
});

test('situações da conciliação e período', () => {
  assert.equal(tomConciliacao('CASADO'), 'AUTHORIZED');
  assert.equal(tomConciliacao('DIVERGENTE'), 'REJECTED');
  assert.equal(tomConciliacao('AGUARDANDO_CARGA'), 'PROCESSING');
  assert.equal(paValido('2027-01'), true);
  assert.equal(paValido('2027-13'), false);
});

test('aba Pagamentos CBS aparece para quem vê a apuração', () => {
  assert.ok(abasVisiveis(['apuracao_view']).includes('pagamentos'));
  assert.ok(!abasVisiveis(['apuracao_export']).includes('pagamentos'));
});

test('administrar a credencial CBS exige admin E apuracao_config', () => {
  assert.equal(podeAdministrarCredencial(['apuracao_config']), false);
  assert.equal(podeAdministrarCredencial(['admin', 'apuracao_view']), false);
  assert.equal(podeAdministrarCredencial(['admin', 'apuracao_config']), true);
  assert.equal(podeAdministrarCredencial(null), false);
});

const cred = (extra: Record<string, unknown> = {}) => ({
  presente: true, impressao: 'abcd1234', kid: 'k1', atualizada_em: '2026-12-04T10:00:00Z',
  validade: { validade: null, situacao: 'NAO_INFORMADA' as const, dias: null }, validacao: null, ...extra,
});
const semConsulta = {
  consulta: { situacao: 'SEM_CONSULTA' as const, em: null, api: null, codigo: null, mensagem: null },
  sincronizacao: { situacao: 'SEM_SINCRONIZACAO' as const, em: null, api: null },
};
const estados = (e: ReturnType<typeof etapasConexao>) => e.map((x) => x.estado).join(',');
const bl = (code: string, escopo: string, message = `motivo ${code}`) => ({ code, escopo, message });
const desativada = { ativa: false, ativada_em: null, ativada_por: null };
const ativa = { ativa: true, ativada_em: '2026-12-07T10:00:00Z', ativada_por: 'u1' };
const prod = (extra: Record<string, unknown> = {}) => ({ habilitado: true, credencial: cred(), ambiente: 'production' as const,
  conexao_real: desativada, bloqueios: [] as ReturnType<typeof bl>[], ...extra });

test('cinco estados separados na ordem pedida: módulo, credencial, conexão real, autenticação, última sincronização', () => {
  const e = etapasConexao({ habilitado: false, credencial: { presente: false, impressao: null, kid: null, atualizada_em: null },
    ambiente: 'production', conexao_real: desativada }, null);
  assert.deepEqual(e.map((x) => x.etapa), ['modulo', 'credencial', 'conexao_real', 'autenticacao', 'sincronizacao']);
  assert.deepEqual(e.map((x) => x.titulo), ['Módulo habilitado', 'Credencial cadastrada', 'Conexão real habilitada',
    'Autenticação validada', 'Última sincronização']);
  assert.equal(estados(e), 'PENDENTE,PENDENTE,PENDENTE,PENDENTE,PENDENTE');
});

test('credencial cadastrada NÃO é conexão real nem autenticação; simulação não tem conexão real', () => {
  const e = etapasConexao(prod(), semConsulta);
  assert.equal(estados(e), 'OK,OK,PENDENTE,PENDENTE,PENDENTE');
  assert.match(e[2].texto, /Desativada: nada é enviado/);
  assert.match(e[3].texto, /Testar conexão/);
  const s = etapasConexao({ habilitado: true, credencial: cred(), ambiente: 'mock' }, semConsulta);
  assert.equal(estados(s), 'OK,OK,NAO_SE_APLICA,PENDENTE,PENDENTE');
});

test('conexão real ativada NÃO é autenticação validada; autenticação validada NÃO é sincronização', () => {
  const e = etapasConexao(prod({ conexao_real: ativa }), semConsulta);
  assert.equal(estados(e), 'OK,OK,OK,PENDENTE,PENDENTE');
  const v = etapasConexao(prod({ conexao_real: ativa, credencial: cred({ validacao: { resultado: 'VALIDADA', em: 'x', codigo: null, mensagem: null } }) }), semConsulta);
  assert.equal(estados(v), 'OK,OK,OK,OK,PENDENTE');
  const c = etapasConexao(prod({ conexao_real: ativa, credencial: cred({ validacao: { resultado: 'VALIDADA', em: 'x', codigo: null, mensagem: null } }) }), {
    consulta: { situacao: 'AUTORIZADA', em: 'x', api: 'debitos', codigo: null, mensagem: null },
    sincronizacao: { situacao: 'CONCLUIDA', em: '2026-12-07T13:00:00Z', api: 'debitos' },
  });
  assert.equal(estados(c), 'OK,OK,OK,OK,OK');
  assert.match(c[4].texto, /recebido e processado em 07\/12\/2026/);
});

test('autenticação recusada, validade vencida e consulta recusada aparecem como falha', () => {
  const e = etapasConexao(prod({ credencial: cred({
    validade: { validade: '2026-11-01', situacao: 'VENCIDA', dias: -33 },
    validacao: { resultado: 'RECUSADA', em: '2026-12-04T10:05:00Z', codigo: 'http_401', mensagem: 'Recusada [HTTP 401]' },
  }) }), semConsulta);
  assert.equal(estados(e), 'OK,FALHA,PENDENTE,FALHA,PENDENTE');
  assert.equal(e[3].texto, 'Recusada [HTTP 401]');
  const r = etapasConexao(prod(), {
    consulta: { situacao: 'RECUSADA', em: 'x', api: 'debitos', codigo: 'ERRO', mensagem: '[HTTP 403] sem escopo' },
    sincronizacao: { situacao: 'SEM_SINCRONIZACAO', em: null, api: null },
  });
  assert.equal(r[4].estado, 'FALHA');
  assert.equal(r[4].texto, '[HTTP 403] sem escopo');
});

test('sem credencial, autenticação e sincronização não herdam resultado antigo', () => {
  const e = etapasConexao(prod({ credencial: { presente: false, impressao: null, kid: null, atualizada_em: null,
    validacao: { resultado: 'VALIDADA', em: 'x', codigo: null, mensagem: null } } }), {
    consulta: { situacao: 'AUTORIZADA', em: 'x', api: 'debitos', codigo: null, mensagem: null },
    sincronizacao: { situacao: 'CONCLUIDA', em: 'x', api: 'debitos' },
  });
  assert.equal(estados(e), 'OK,PENDENTE,PENDENTE,PENDENTE,PENDENTE');
});

test('motivo por ação: cadastrar só depende do conector e do cofre; testar também do contrato', () => {
  const producao = { bloqueios: [bl('CREDENCIAL_AUSENTE', 'workspace'), bl('CONTRATO_NAO_CONFIRMADO', 'orgao', 'Formato do /token não publicado.')] };
  assert.equal(motivoAcaoBloqueada(producao, 'cadastrar'), null); // salvar só cifra: liberado
  assert.equal(motivoAcaoBloqueada(producao, 'testar'), 'Formato do /token não publicado.');
  const semCofre = { bloqueios: [bl('COFRE_INDISPONIVEL', 'instalacao', 'Cofre sem chave.')] };
  assert.equal(motivoAcaoBloqueada(semCofre, 'cadastrar'), 'Cofre sem chave.');
  assert.equal(motivoAcaoBloqueada({ bloqueios: [bl('CONECTOR_NAO_CONFIGURADO', 'instalacao', 'Sem conector.')] }, 'cadastrar'), 'Sem conector.');
  // módulo desabilitado, vínculo ainda não pedido e terceiros não impedem cadastrar nem testar
  assert.equal(motivoAcaoBloqueada({ bloqueios: [bl('MODULO_DESABILITADO', 'workspace'), bl('VINCULO_RAIZ_AUSENTE', 'workspace')] }, 'testar'), null);
  assert.equal(motivoAcaoBloqueada({ bloqueios: [bl('A', 'orgao', 'x.'), bl('B', 'orgao', 'x.')] }, 'testar'), 'x.');
  assert.equal(motivoAcaoBloqueada(null, 'testar'), null);
});

test('conexão real desativada no workspace impede testar (fala com a Receita), não impede cadastrar', () => {
  const m = prod({ bloqueios: [bl('CONEXAO_REAL_DESATIVADA', 'workspace', 'Conexão real desativada.'), bl('VINCULO_RAIZ_AUSENTE', 'workspace')] });
  assert.equal(motivoAcaoBloqueada(m, 'cadastrar'), null);
  assert.equal(motivoAcaoBloqueada(m, 'testar'), 'Conexão real desativada.');
  const e = etapasConexao(m, semConsulta);
  assert.equal(estados(e), 'OK,OK,PENDENTE,BLOQUEADA,PENDENTE');
  assert.match(e[3].texto, /Teste indisponível agora: Conexão real desativada\./);
});

test('instalação ou órgão bloqueando: conexão real e autenticação mostram o motivo; o cadastro continua "Sim"', () => {
  const e = etapasConexao(prod({ conexao_real: ativa, bloqueios: [bl('REAL_DESLIGADO_NA_INSTALACAO', 'instalacao', 'Instalação não liberou.')] }), semConsulta);
  assert.equal(estados(e), 'OK,OK,BLOQUEADA,BLOQUEADA,PENDENTE');
  assert.match(e[2].texto, /Ativada no workspace, mas impedida agora: Instalação não liberou\./);
  const vazio = etapasConexao(prod({ credencial: { presente: false, impressao: null, kid: null, atualizada_em: null },
    bloqueios: [bl('CONTRATO_NAO_CONFIRMADO', 'orgao')] }), null);
  assert.equal(estados(vazio), 'OK,PENDENTE,BLOQUEADA,PENDENTE,PENDENTE');
  // resultado já obtido do órgão prevalece sobre o bloqueio atual
  const validada = etapasConexao(prod({ conexao_real: ativa, credencial: cred({ validacao: { resultado: 'VALIDADA', em: 'x', codigo: null, mensagem: null } }),
    bloqueios: [bl('CONECTOR_INDISPONIVEL', 'instalacao')] }), semConsulta);
  assert.equal(estados(validada), 'OK,OK,BLOQUEADA,OK,PENDENTE');
});

test('raiz com outro workspace (matriz/filial): não testa, não ativa, e o motivo aparece', () => {
  const outro = bl('VINCULO_RAIZ_DE_OUTRO_WORKSPACE', 'workspace', 'A raiz 33444555 já está com outro workspace.');
  const m = prod({ bloqueios: [bl('CONEXAO_REAL_DESATIVADA', 'workspace'), outro], consulta_automatica: false });
  assert.equal(motivoAcaoBloqueada(m, 'cadastrar'), null); // a própria credencial pode ser guardada (nada é copiado)
  assert.match(motivoAcaoBloqueada(m, 'testar') || '', /já está com outro workspace/);
  assert.equal(motivoNaoAtivar(m), 'A raiz 33444555 já está com outro workspace.');
  const e = etapasConexao(m, semConsulta);
  assert.equal(e[2].estado, 'BLOQUEADA');
  assert.match(e[2].texto, /Indisponível agora: A raiz 33444555/);
});

test('ativar: consulta automática ligada ou demonstração impedem; o resto só pede a confirmação', () => {
  assert.equal(motivoNaoAtivar(prod({ consulta_automatica: false })), null);
  assert.match(motivoNaoAtivar(prod({ consulta_automatica: true })) || '', /Desligue a consulta automática/);
  assert.equal(motivoNaoAtivar(prod({ consulta_automatica: false, bloqueios: [bl('DEMO_OFICIAL', 'workspace', 'Demonstração.')] })), 'Demonstração.');
  assert.equal(motivoNaoAtivar(null), 'Configuração da apuração indisponível.');
});

const hist = (subject: string | null, extra: Record<string, unknown> = {}) => ({ history: [{
  environment: 'production', fingerprint_sha256: 'f', subject_cnpj: subject, not_before: '2026-01-01T00:00:00Z',
  not_after: '2027-06-01T00:00:00Z', is_active: true, created_at: 'x', replaced_at: null, replaced_by_fingerprint: null,
  material_purged: false, ...extra }] });
const hoje = new Date('2026-12-07T12:00:00Z');

test('certificado: confere, mesma raiz (matriz/filial), divergente, sem CNPJ, ausente, simulação', () => {
  const cnpj = '33444555000181';
  assert.equal(conferirCertificado(hist(cnpj), cnpj, 'production', hoje).estado, 'CONFERE');
  const filial = conferirCertificado(hist('33444555000262'), cnpj, 'production', hoje);
  assert.equal(filial.estado, 'MESMA_RAIZ');
  assert.match(filial.texto, /de uma filial da mesma raiz \(33\.444\.555\/0002-62\).*não dá acesso, sozinho/);
  assert.match(conferirCertificado(hist(cnpj), '33444555000262', 'production', hoje).texto, /da matriz/);
  assert.equal(conferirCertificado(hist('66777888000181'), cnpj, 'production', hoje).estado, 'DIVERGENTE');
  assert.equal(conferirCertificado(hist(null), cnpj, 'production', hoje).estado, 'SEM_CNPJ');
  // só o certificado ATIVO do MESMO ambiente conta
  assert.equal(conferirCertificado(hist(cnpj, { environment: 'restricted' }), cnpj, 'production', hoje).estado, 'AUSENTE');
  assert.equal(conferirCertificado(hist(cnpj, { is_active: false }), cnpj, 'production', hoje).estado, 'AUSENTE');
  assert.equal(conferirCertificado(hist(cnpj), cnpj, 'mock', hoje).estado, 'NAO_SE_APLICA');
  assert.equal(conferirCertificado(null, cnpj, 'production', hoje).estado, 'INDISPONIVEL');
  assert.match(conferirCertificado(hist(cnpj, { not_after: '2026-11-30T00:00:00Z' }), cnpj, 'production', hoje).texto, /vencido em/);
  // o aviso deixa claro que o certificado não autoriza a credencial nem a substitui
  assert.match(AVISO_CERTIFICADO, /não comprova que a credencial CBS foi autorizada/);
  assert.match(AVISO_CERTIFICADO, /não substitui o client_id e o client_secret/);
});

test('CNPJ com máscara e tipo de estabelecimento', () => {
  assert.equal(formatarCnpj('33444555000181'), '33.444.555/0001-81');
  assert.equal(formatarCnpj('12ABC34501DE35'), '12.ABC.345/01DE-35');
  assert.equal(formatarCnpj('123'), '123');
  assert.equal(tipoEstabelecimento('33444555000181'), 'MATRIZ');
  assert.equal(tipoEstabelecimento('33444555000262'), 'FILIAL');
});
