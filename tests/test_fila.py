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
    """Lê o cron do publicar.yml e devolve os horários (UTC) em que ele roda num dia."""
    import re
    from pathlib import Path
    yml = (Path(__file__).resolve().parent.parent / ".github/workflows/publicar.yml").read_text()
    minutos, horas = re.search(r'cron: "([\d,*/]+) ([\d,\-*/]+) \* \* \*"', yml).groups()

    def expandir(campo, maximo):
        valores = set()
        for parte in campo.split(","):
            if parte.startswith("*/"):
                valores |= set(range(0, maximo, int(parte[2:])))
            elif "-" in parte:
                a, b = map(int, parte.split("-"))
                valores |= set(range(a, b + 1))
            else:
                valores.add(int(parte))
        return valores
    return {(h, m) for h in expandir(horas, 24) for m in expandir(minutos, 60)}


def test_grade_neogen_e_lida():
    g = fila.ler_grade(GRADE_NEOGEN)
    assert [(d, h.strftime("%H:%M")) for d, h in g.vagas] == [(0, "19:00"), (2, "12:00"), (4, "21:00"), (5, "20:00")]


def test_toda_vaga_da_grade_tem_um_run_do_cron_em_ate_30_min():
    rodadas = _horas_do_cron()
    g = fila.ler_grade(GRADE_NEOGEN)
    vagas = list(_primeiras(g, 4))
    for vaga in vagas:
        assert fila.no_ciclo(vaga)
        utc = vaga.astimezone(timezone.utc)
        inicio = utc.hour * 60 + utc.minute
        depois = [(h * 60 + m - inicio) % 1440 for h, m in rodadas]
        assert min(depois) <= 30, f"nenhum run do cron até 30 min depois de {vaga}"


def test_sexta_21h_e_sabado_meia_noite_utc():
    g = fila.ler_grade(GRADE_NEOGEN)
    sexta = next(v for v in _primeiras(g, 4) if v.weekday() == 4)
    utc = sexta.astimezone(timezone.utc)
    assert (utc.weekday(), utc.hour, utc.minute) == (5, 0, 0)
    assert (0, 3) in _horas_do_cron()


def test_cron_nao_roda_de_madrugada():
    assert all(h == 0 or 11 <= h <= 23 for h, _ in _horas_do_cron())


def _primeiras(grade, n):
    gerador = grade.proximas(datetime(2026, 12, 13, 0, 0, tzinfo=fila.TZ))
    return [next(gerador) for _ in range(n)]
