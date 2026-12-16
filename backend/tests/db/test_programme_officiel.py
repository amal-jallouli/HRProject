"""SA-70 : le programme officiel du Génie Informatique (IIT) remplace la démonstration."""

from collections import Counter

import pytest
from app.agents.tools import build_read_registry
from app.agents.tools.base import ToolContext
from app.db import seed
from app.db.seed_genie_informatique import PROGRAM_NAME, official_subjects
from app.db.seed_subjects import subjects_for
from app.models import Program, Subject
from sqlalchemy import delete, func, select

from tests.conftest import TODAY


def test_chaque_annee_officielle_totalise_60_credits():
    credits: Counter = Counter()
    heures = 0
    for matiere in official_subjects():
        annee = (matiere.semester + 1) // 2
        if matiere.option_name is None:
            credits[(matiere.track, annee)] += matiere.credits
            heures += matiere.hours or 0
    assert credits == {
        (None, 1): 60,
        ("GLID", 2): 60,
        ("ARSI", 2): 60,
        ("GLID", 3): 55,  # + une option de 5 crédits
        ("ARSI", 3): 55,
    }
    assert heures == 805


def test_chaque_option_vaut_5_credits():
    options: Counter = Counter()
    for matiere in official_subjects():
        if matiere.option_name:
            options[(matiere.track, matiere.option_name)] += matiere.credits
    assert len(options) == 8 and set(options.values()) == {5}


@pytest.fixture
def programme(db) -> Program:
    seed.seed(db)
    return db.scalar(select(Program).where(Program.name == PROGRAM_NAME))


def test_le_seed_remplace_les_matieres_fictives(db, programme):
    db.execute(delete(Subject).where(Subject.program_id == programme.id))
    for semester, name, credits in subjects_for(PROGRAM_NAME):  # ancienne démonstration
        db.add(Subject(program_id=programme.id, semester=semester, name=name, credits=credits))
    db.add(Subject(program_id=programme.id, semester=1, name="Ajout du responsable", credits=1))
    db.commit()
    autres = select(func.count()).select_from(Subject).where(Subject.program_id != programme.id)
    avant = db.scalar(autres)

    assert seed.seed(db)["subjects"] == len(official_subjects())
    assert seed.seed(db)["subjects"] == 0  # relancer ne crée pas de doublon

    noms = set(db.scalars(select(Subject.name).where(Subject.program_id == programme.id)))
    assert "Systèmes distribués" not in noms and "Data Mining" in noms
    assert "Ajout du responsable" in noms
    assert db.scalar(autres) == avant


def test_l_api_publique_filtre_par_specialite(client, programme):
    url = f"/api/v1/catalogue/programs/{programme.id}/subjects"
    matieres = client.get(url, params={"track": "glid"}).json()
    assert {m["track"] for m in matieres} == {None, "GLID"}
    data_mining = next(m for m in matieres if m["name"] == "Data Mining")
    assert (data_mining["hours"], data_mining["credits"]) == (42, 3)


def test_l_agent_recoit_un_programme_condense(db, programme):
    contexte = ToolContext(db=db, provider=None, today=TODAY)  # type: ignore[arg-type]
    registre = build_read_registry()
    arguments = {"program_id": str(programme.id)}
    complet = registre.execute("matieres_formation", contexte, arguments).data
    assert "ARSI, GLID" in complet["avertissements"][0]
    assert "Data Mining (3 cr.)" in complet["programme"]["Semestre 3 - GLID"]
    semestre = registre.execute(
        "matieres_formation", contexte, {**arguments, "semestre": 3, "specialite": "ARSI"}
    ).data
    assert len(semestre["results"]) == 12  # liste courte : détail complet
