from datetime import datetime, timedelta, timezone

import pytest

import fila


def test_ler_data_sem_fuso_vira_brasilia():
    dt = fila.ler_data("2026-12-15T18:00")
    assert dt.tzinfo is not None and dt.utcoffset() == timedelta(hours=-3)
    assert dt == datetime(2026, 12, 15, 21, 0, tzinfo=timezone.utc)


@pytest.mark.parametrize("valor,utc_hora", [
    ("2026-12-15T18:00:00-03:00", 21),
    ("2026-12-15T21:00:00Z", 21),
    ("2026-12-15 18:00", 21),
])
def test_ler_data_formatos(valor, utc_hora):
    assert fila.ler_data(valor).astimezone(timezone.utc).hour == utc_hora


def test_ler_data_invalida_e_vazia():
    assert fila.ler_data(None) is None and fila.ler_data("") is None
    with pytest.raises(ValueError, match="publicar_em"):
        fila.ler_data("sexta 18h")


def test_comparacao_entre_com_e_sem_fuso_funciona():
    agora = datetime.now(timezone.utc)
    assert fila.ler_data("2000-01-01T10:00") < agora


def test_ler_grade():
    g = fila.ler_grade("ter 18:00, qui 18h30; Sáb 10:00")
    assert [(d, h.strftime("%H:%M")) for d, h in g.vagas] == [(1, "18:00"), (3, "18:30"), (5, "10:00")]
    assert fila.ler_grade("ter/qui 18:00").vagas == fila.ler_grade("qui 18:00, ter 18:00").vagas
    assert fila.ler_grade("") is None
    with pytest.raises(ValueError):
        fila.ler_grade("terça às 6")


def test_assinatura_muda_com_a_grade():
    assert fila.ler_grade("ter 18:00").assinatura != fila.ler_grade("qui 18:00").assinatura


def test_proximas_vagas_e_distribuicao_sem_repetir():
    g = fila.ler_grade("ter 18:00, qui 18:00")
    agora = datetime(2026, 12, 15, 18, 5, tzinfo=fila.TZ)        # terça, logo depois da vaga
    ocupada = datetime(2026, 12, 17, 21, 0, tzinfo=timezone.utc)  # quinta 18h, em UTC
    dist = fila.distribuir(["a", "b"], [ocupada], g, agora)
    assert dist["a"] == datetime(2026, 12, 22, 18, 0, tzinfo=fila.TZ)   # terça seguinte
    assert dist["b"] == datetime(2026, 12, 24, 18, 0, tzinfo=fila.TZ)


def test_no_ciclo():
    assert fila.no_ciclo(datetime(2026, 12, 15, 21, 30, tzinfo=fila.TZ))
    assert not fila.no_ciclo(datetime(2026, 12, 15, 21, 31, tzinfo=fila.TZ))
    assert not fila.no_ciclo(datetime(2026, 12, 15, 7, 59, tzinfo=fila.TZ))


# ------------------------------------------------- grade da NeoGen e cron ---

GRADE_NEOGEN = "seg 19:00, qua 12:00, sex 21:00, sab 20:00"


def _horas_do_cron():
    """Horários (Brasília) em que o Cloud Scheduler dispara o publicar num dia."""
    from deploy import gcp
    assert gcp.FUSO == str(fila.TZ)
    minutos, horas, *resto = gcp.JOBS["publicar"].cron.split()
    assert resto == ["*", "*", "*"]
    a, b = map(int, horas.split("-"))
    return {(h, int(m)) for h in range(a, b + 1) for m in minutos.split(",")}


def test_grade_neogen_e_lida():
    g = fila.ler_grade(GRADE_NEOGEN)
    assert [(d, h.strftime("%H:%M")) for d, h in g.vagas] == [(0, "19:00"), (2, "12:00"), (4, "21:00"), (5, "20:00")]


def test_toda_vaga_da_grade_cai_no_minuto_exato_de_um_disparo():
    rodadas = _horas_do_cron()
    for vaga in _primeiras(fila.ler_grade(GRADE_NEOGEN), 4):
        assert fila.no_ciclo(vaga)
        assert (vaga.hour, vaga.minute) in rodadas


def test_cron_acompanha_a_janela_do_ciclo():
    rodadas = _horas_do_cron()
    assert min(rodadas) == (fila.CICLO_INICIO.hour, fila.CICLO_INICIO.minute)
    assert max(rodadas) == (fila.CICLO_FIM.hour, fila.CICLO_FIM.minute)


def test_github_nao_agenda_publicacao():
    """Duas agendas ligadas publicariam em dobro. Só o vigia (leitura) tem schedule."""
    from pathlib import Path
    pasta = Path(__file__).resolve().parent.parent / ".github/workflows"
    assert [y.name for y in pasta.glob("*.yml") if "\n  schedule:" in y.read_text()] == ["vigia.yml"]
    assert "--vigia" in (pasta / "vigia.yml").read_text()


def _primeiras(grade, n):
    gerador = grade.proximas(datetime(2026, 12, 13, 0, 0, tzinfo=fila.TZ))
    return [next(gerador) for _ in range(n)]
