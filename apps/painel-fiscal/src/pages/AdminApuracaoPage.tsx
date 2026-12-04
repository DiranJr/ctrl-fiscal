import React, { useState } from 'react';
import { Badge, Button, ErrorState, Input, Modal, PageHeader, Select, Table } from '@ctrl-fiscal/ui';
import { AmbienteApuracao, DecisaoVinculo, NOME_AMBIENTE, VinculoAdmin } from '@ctrl-fiscal/api-client';
import { useFiscal } from '../context/FiscalContext.js';
import { Notice } from '../components/screen/Notice.js';
import { dataHora, mensagemErro, Mono, useCarga } from '../components/apuracao/comum.js';
import { confirmacaoRaizOk, normalizarRaiz } from '../components/apuracao/regras.js';

type Decisao = DecisaoVinculo['decisao'];
const TITULO: Record<Decisao, string> = { APROVAR: 'Aprovar vínculo', RECUSAR: 'Recusar pedido', REVOGAR: 'Revogar vínculo' };

/** SUPER_ADMIN: pedidos de vínculo de workspace à raiz do CNPJ (um por raiz e ambiente). */
export const AdminApuracaoPage: React.FC = () => {
  const { user, clients, showToast } = useFiscal();
  const api = clients.apuracao;
  const [status, setStatus] = useState('PENDENTE');
  const [alvo, setAlvo] = useState<{ v: VinculoAdmin; d: Decisao } | null>(null);
  const [raiz, setRaiz] = useState('');
  const [amb, setAmb] = useState('');
  const [motivo, setMotivo] = useState('');
  const [ocupado, setOcupado] = useState(false);
  const lista = useCarga('vínculos apuração', async () => (api && user?.is_super_admin ? api.listarVinculosAdmin(status) : []),
    [api, status, user?.is_super_admin]);

  if (!user?.is_super_admin) return <ErrorState title="Sem acesso" message="Só o SUPER_ADMIN decide vínculos da apuração." />;
  if (!api) return <Notice variant="neutral">Indisponível no modo demonstração.</Notice>;

  const abrir = (v: VinculoAdmin, d: Decisao) => {
    setAlvo({ v, d });
    setRaiz('');
    setAmb('');
    setMotivo('');
  };
  const exigeMotivo = alvo?.d !== 'APROVAR';
  const pronto = !!alvo && confirmacaoRaizOk(raiz, alvo.v.cnpj_raiz) && amb === alvo.v.ambiente && (!exigeMotivo || motivo.trim().length >= 3);

  const decidir = async () => {
    if (!alvo) return;
    setOcupado(true);
    try {
      await api.decidirVinculo(alvo.v.id, { decisao: alvo.d, motivo: motivo.trim() || null,
        confirmation_cnpj_raiz: normalizarRaiz(raiz), confirmation_ambiente: amb as AmbienteApuracao });
      showToast('Decisão registrada.', 'success');
      setAlvo(null);
      await lista.recarregar();
    } catch (err) {
      showToast(mensagemErro(err), 'error');
    } finally {
      setOcupado(false);
    }
  };

  return (
    <div className="pf-stack">
      <PageHeader title="Vínculos da apuração" description="Cada raiz de CNPJ só pode ter um workspace vinculado por ambiente. Aprovar libera consultas para aquele workspace."
        secondaryActions={<Select aria-label="Situação" value={status} onChange={(e) => setStatus(e.target.value)}
          options={['PENDENTE', 'ATIVO', 'RECUSADO', 'REVOGADO', 'CANCELADO', 'TODOS'].map((s) => ({ value: s, label: s.charAt(0) + s.slice(1).toLowerCase() }))} />} />
      {lista.erro && <Notice variant="error" title="Erro">{lista.erro}</Notice>}
      <Table<VinculoAdmin>
        caption="Pedidos e vínculos"
        data={lista.dados || []}
        isLoading={lista.carregando}
        keyExtractor={(v) => v.id}
        emptyMessage="Nenhum vínculo nesta situação."
        columns={[
          { key: 'empresa', header: 'Workspace', render: (v) => <>{v.company_name}<div><Mono>{v.cnpj}</Mono></div></> },
          { key: 'raiz', header: 'Raiz', render: (v) => <Mono>{v.cnpj_raiz}</Mono> },
          { key: 'ambiente', header: 'Ambiente', render: (v) => NOME_AMBIENTE[v.ambiente] },
          { key: 'solicitante', header: 'Pedido por', render: (v) => <>{v.solicitante.name || '—'}<div style={{ fontSize: '0.75rem' }}>{dataHora(v.solicitado_em)}</div></> },
          { key: 'status', header: 'Situação', render: (v) => <Badge status={v.status === 'ATIVO' ? 'AUTHORIZED' : v.status === 'PENDENTE' ? 'PROCESSING' : 'DRAFT'} customLabel={v.status.toLowerCase()} size="sm" /> },
          { key: 'acoes', header: 'Ações', render: (v) => (
            <div style={{ display: 'flex', gap: '0.35rem', flexWrap: 'wrap' }}>
              {v.status === 'PENDENTE' && <Button size="sm" onClick={() => abrir(v, 'APROVAR')}>Aprovar</Button>}
              {v.status === 'PENDENTE' && <Button size="sm" variant="outline" onClick={() => abrir(v, 'RECUSAR')}>Recusar</Button>}
              {v.status === 'ATIVO' && <Button size="sm" variant="danger" onClick={() => abrir(v, 'REVOGAR')}>Revogar</Button>}
            </div>
          ) },
        ]}
      />
      <Modal isOpen={!!alvo} onClose={() => setAlvo(null)} title={alvo ? TITULO[alvo.d] : ''}
        description="Confirme digitando a raiz do CNPJ e escolhendo o ambiente do pedido."
        footer={<>
          <Button variant="ghost" onClick={() => setAlvo(null)}>Voltar</Button>
          <Button variant={alvo?.d === 'APROVAR' ? 'primary' : 'danger'} disabled={!pronto} isLoading={ocupado} onClick={decidir}>Confirmar</Button>
        </>}>
        {alvo && (
          <div className="pf-stack" style={{ gap: '0.75rem' }}>
            <p style={{ margin: 0, fontSize: '0.875rem' }}>{alvo.v.company_name} · raiz <Mono>{alvo.v.cnpj_raiz}</Mono> · {NOME_AMBIENTE[alvo.v.ambiente]}</p>
            <Input label="Raiz do CNPJ" value={raiz} onChange={(e) => setRaiz(e.target.value)} maxLength={10} autoComplete="off" />
            <Select label="Ambiente" value={amb} onChange={(e) => setAmb(e.target.value)}
              options={[{ value: '', label: 'Selecione' }, ...(['mock', 'restricted', 'production'] as AmbienteApuracao[]).map((a) => ({ value: a, label: NOME_AMBIENTE[a] }))]} />
            {exigeMotivo && <Input label="Motivo" value={motivo} onChange={(e) => setMotivo(e.target.value)} maxLength={300} />}
          </div>
        )}
      </Modal>
    </div>
  );
};
