"""Programme OFFICIEL du Cycle Ingénieur - Génie Informatique de l'IIT (SA-70).

Recopié des tableaux fournis par l'IIT (intitulés conservés tels quels). 60 crédits par an :
- 1re année (S1-S2) : tronc commun. Le tableau n'indique que les coefficients (total 60), repris
  ici comme crédits ;
- 2e année (S3-S4) et 3e année (S5-S6) : spécialité GLID (Génie Logiciel et Informatique
  Décisionnelle) ou ARSI (réseaux et systèmes), avec une option de 5 crédits en 3e année.
Le volume horaire n'est publié que pour la 2e année GLID ; le contenu, pour les options 3 GLID.
"""

from dataclasses import dataclass

PROGRAM_NAME = "Cycle Ingénieur - Génie Informatique"


@dataclass(frozen=True)
class OfficialSubject:
    semester: int
    module: str
    name: str
    credits: int
    hours: int | None = None
    track: str | None = None  # spécialité ; None : tronc commun
    option_name: str | None = None
    description: str | None = None


#: (semestre, module, [(matière, crédits[, heures])])
_Block = tuple[int, str, list[tuple]]

_TRONC_COMMUN: list[_Block] = [
    (
        1,
        "Mathématiques Fondamentales",
        [("Mathématiques pour l'ingénieur", 2), ("Probabilité et Statistiques", 2)],
    ),
    (
        1,
        "Concepts de base des systèmes",
        [("Système d'Exploitation", 3), ("Transmission de données", 2)],
    ),
    (
        1,
        "Informatique Fondamentale 1",
        [
            ("Algorithmique et programmation procédurale en langage C", 3),
            ("Programmation Python", 3),
            ("Programmation Web 1", 2),
            ("Bases de données", 3),
        ],
    ),
    (1, "Architecture Système", [("Architectures des Ordinateurs", 2), ("Systèmes Logiques", 2)]),
    (
        1,
        "Préparation à la carrière professionnelle 1",
        [
            ("Préparation à la certification DELF I", 3),
            ("CE et management des entreprises", 1),
            ("Comptabilité pour l'ingénieur", 1),
            ("Méthodologie de recherche", 1),
        ],
    ),
    (
        2,
        "Mathématiques Appliquées",
        [
            ("Analyse numérique", 1),
            ("Recherche Opérationnelle et Aide à la Déscision", 2),
            ("Algorithmique II et Complexité des algorithmes", 3),
        ],
    ),
    (
        2,
        "IA et multimédia",
        [
            ("Intelligence Artificielle", 3),
            ("Techniques multimédia", 1),
            ("Programmation Web 2", 2),
        ],
    ),
    (
        2,
        "Informatique Fondamentale 2",
        [
            ("Programmation Orientée Objets", 3),
            ("Méthodologie d'analyse et de conception des logiciels", 3),
            ("Théorie des Langages et Compilation", 2),
        ],
    ),
    (
        2,
        "Administration des systèmes et reseaux 1",
        [
            ("Architecture et protocoles reseaux (CCNA1)", 2),
            ("Administration des systèmes et réseaux sous windows", 2),
            ("Administration des systèmes et réseaux sous Linux (LPI 101)", 2),
        ],
    ),
    (
        2,
        "Préparation à la carrière professionnelle 2",
        [
            ("Préparation à la certification DELF II", 3),
            ("Projet personnel et environnement juridique", 1),
        ],
    ),
]

_GLID: list[_Block] = [
    (
        3,
        "Génie Logiciel",
        [("Génie logiciel (SDLC)", 3, 35), ("Qualité et Test Logiciels", 3, 35)],
    ),
    (
        3,
        "Systèmes distribués 1",
        [
            ("Programmation Concurrente et Parallèle", 3, 35),
            ("Développement des systèmes Communicants", 2, 28),
        ],
    ),
    (
        3,
        "Développement des logiciels1",
        [
            ("Programmation .NET", 3, 35),
            ("Programmation Web avancée", 3, 35),
            ("Interface Homme/Machine", 2, 28),
        ],
    ),
    (
        3,
        "Infomatique Décisionnelle 1",
        [
            ("Data Warehouse", 2, 35),
            ("Administration des Bases de données", 2, 28),
            ("Data Mining", 3, 42),
        ],
    ),
    (
        3,
        "Préparation à la carrière professionnelle 3",
        [
            ("Préparation à la certification IELTS 1", 3, 35),
            ("Analyse économique des projets innovants", 1, 21),
        ],
    ),
    (
        4,
        "Génie Logiciel Avancée",
        [
            ("Modélisation avancée des Systèmes d'Information", 2, 35),
            ("Application dans l'entreprise: processus et intégration", 3, 35),
        ],
    ),
    (
        4,
        "Développement des logiciels 2",
        [
            ("Développement des composants distribués: WEB (JSP,Servlet,JSTL)", 2, 28),
            ("Programmation Mobile", 2, 35),
            ("Framework web", 2, 35),
        ],
    ),
    (4, "Systèmes distribués 2", [("Cloud computing", 3, 35), ("ERP", 2, 28)]),
    (
        4,
        "Informatique Décisionnelle 2",
        [("Business Intelligence", 2, 28), ("Deep Learning", 3, 35)],
    ),
    (
        4,
        "Préparation à la carrière professionnelle 4",
        [
            ("Accompagnement startup et création d'entreprise", 1, 21),
            ("Travail en équipe et leadership en ingénierie", 1, 21),
            ("Préparation à la certification IELTS 2", 3, 35),
        ],
    ),
    (4, "Projet de fin d'année", [("Projet de fin d'année", 4, 42)]),
    (
        5,
        "Préparation à la carrière professionnelle 5",
        [
            ("Préparation à la carrière professionnelle et développement personnel", 2),
            ("Conduite de projets", 2),
            ("Préparation à la certification IELTS 3", 2),
        ],
    ),
    (5, "Nouvelles technologies", [("Devops", 3), ("Cross Plateforme", 2)]),
    (
        5,
        "Génie Logiciel Avancé",
        [
            ("Architecture orientée services", 2),
            ("Conception agile de solution d'entreprise", 3),
            ("Architecture logicielle évoluée: J2EE -Framework Spring", 3),
        ],
    ),
    (5, "Informatique Décisionnelle 3", [("Big Data", 3), ("Data Science", 3)]),
]

_ARSI: list[_Block] = [
    (
        3,
        "Protocoles Reseaux",
        [
            ("Ingénierie des protocoles (IPV6)", 3),
            ("Composants et systèmes de comminication optique", 2),
        ],
    ),
    (
        3,
        "Systèmes distribués 1",
        [
            ("Programmation Concurrente et Parallèle", 3),
            ("Développement des systèmes Communicants", 2),
        ],
    ),
    (
        3,
        "Développement des logiciels1",
        [
            ("Programmation .NET", 3),
            ("Programmation Web avancée", 3),
            ("Interface Homme/Machine", 2),
        ],
    ),
    (
        3,
        "Administration systèmes et reseaux",
        [
            ("Administration des systèmes et réseaux sous windows", 3),
            ("Administration des systèmes et réseaux sous linux", 2),
            ("Routage et commutation (CCNA2)", 2),
        ],
    ),
    (
        3,
        "Préparation à la carrière professionnelle 3",
        [
            ("Préparation à la certification IELTS 1", 3),
            ("Analyse économique des projets innovants", 1),
        ],
    ),
    (
        4,
        "conception et sécurité des reseaux 1",
        [
            ("Conception reseaux (CCNA3)", 2),
            ("Fondement de sécurité informatique", 2),
            ("HCNA", 2),
        ],
    ),
    (
        4,
        "Développement des logiciels 2",
        [
            ("Développement des composants distribués: WEB (JSP,Servlet,JSTL)", 2),
            ("Programmation Mobile", 2),
            ("Framework web", 2),
        ],
    ),
    (
        4,
        "Systèmes distribués 2",
        [("Administration des Bases de données", 2), ("Cloud computing", 3)],
    ),
    (4, "Réseaux et interconnection", [("Réseaux mobiles", 3), ("Mini-Projet", 2)]),
    (
        4,
        "Préparation à la carrière professionnelle 4",
        [
            ("Accompagnement startup et création d'entreprise", 1),
            ("Travail en équipe et leadership en ingénierie", 1),
            ("Préparation à la certification IELTS 2", 3),
        ],
    ),
    (4, "Projet de fin d'année", [("Projet de fin d'année", 4)]),
    (
        5,
        "Préparation à la carrière professionnelle 5",
        [
            ("Préparation à la carrière professionnelle et développement personnel", 2),
            ("Conduite de projets", 2),
            ("Préparation à la certification IELTS 3", 2),
        ],
    ),
    (
        5,
        "Nouvelles technologies",
        [
            ("Cross plateforme", 3),
            ("Devops", 3),
            ("Architecture logicielle évoluée: J2EE -Framework Spring", 2),
        ],
    ),
    (
        5,
        "conception et sécurité des reseaux 2",
        [("Technologie WAN (CCNA 4)", 2), ("Sécurité des infrastructures reseaux (CCNAS)", 3)],
    ),
    (
        5,
        "Simulation des reseaux",
        [("Cyber Security 1-2", 3), ("Qualité de services réseaux", 3)],
    ),
]

#: Les stages et le PFE figurent dans les 60 crédits de la 3e année des deux spécialités.
_STAGES: list[_Block] = [
    (6, "Stages", [("Stage d'initiation", 3), ("Stage de perfectionnement", 3), ("PFE", 24)])
]

_OPTIONS: dict[str, dict[str, list[tuple[str, int]]]] = {
    "GLID": {
        "Système distribué": [("Internet of Things (IoT)", 3), ("Architecture Cloud", 2)],
        "Système embarqué": [("Developpement Embarqué", 3), ("Automotive Systems", 2)],
        "Sécurité": [("Clean Architecture", 3), ("Sécurité Informatique", 2)],
        "IA avancée": [("Deep Learning Avancé", 3), ("Vision par Ordinateur et NLP", 2)],
    },
    "ARSI": {
        "Système distribué": [("Internet of Things (IoT)", 3), ("Architecture Cloud", 2)],
        "Système embarqué": [("Developpement Embarqué", 3), ("Automotive Systems", 2)],
        "Sécurité": [("Clean Architecture", 3), ("Hacking", 2)],
        "Data Science": [("Big Data", 3), ("Machine Learning", 2)],
    },
}

#: Résumé des contenus du document « Description des Modules Optionnels - 3 GLID » (2025-2026).
_CONTENUS_GLID = {
    "Deep Learning Avancé": (
        "Réseaux neuronaux avancés avec PyTorch ; Transformers et NLP ; génération de texte et "
        "d'images ; grands modèles de langage (LLM) ; GAN, Vision Transformer, modèles de "
        "diffusion ; RAG et agents IA."
    ),
    "Vision par Ordinateur et NLP": (
        "Détection d'objets (YOLO) ; segmentation sémantique et d'instances (UNet) ; annotation "
        "de données (Roboflow)."
    ),
    "Internet of Things (IoT)": (
        "Composants, outils et plateformes IoT ; analyse de données IoT ; passerelle IoT ; "
        "projets pratiques sur Arduino."
    ),
    "Architecture Cloud": (
        "Principes du cloud et infrastructure AWS ; instances EC2 ; bases de données cloud ; "
        "réseau et sécurité VPC ; haute disponibilité, équilibrage de charge et surveillance."
    ),
    "Clean Architecture": (
        "Principes de la Clean Architecture ; logiciels testables, évolutifs et à faible "
        "couplage ; design patterns ; clean code ; application à des projets orientés objet."
    ),
    "Sécurité Informatique": (
        "Gestion de la sécurité et des risques ; identités et authentification ; sécurité des "
        "réseaux ; cryptographie ; développement sécurisé (SSDLC) ; sécurité web et tests "
        "d'intrusion ; données personnelles."
    ),
    "Automotive Systems": (
        "Systèmes embarqués automobiles ; modélisation et contrôle ; dynamique des véhicules ; "
        "capteurs et actionneurs ; véhicules autonomes et connectés ; normes de sécurité."
    ),
    "Developpement Embarqué": (
        "Systèmes à microcontrôleurs ; capteurs, actionneurs et protocoles embarqués ; "
        "programmation bas niveau ; systèmes d'exploitation temps réel (RTOS)."
    ),
}


def official_subjects() -> list[OfficialSubject]:
    """Toutes les matières : tronc commun, puis chaque spécialité avec ses options et stages."""
    matieres = [
        OfficialSubject(semestre, module, *matiere)
        for semestre, module, lignes in _TRONC_COMMUN
        for matiere in lignes
    ]
    for track, blocs in (("GLID", _GLID), ("ARSI", _ARSI)):
        matieres += [
            OfficialSubject(semestre, module, *matiere, track=track)
            for semestre, module, lignes in [*blocs, *_STAGES]
            for matiere in lignes
        ]
        matieres += [
            OfficialSubject(
                5,
                "Modules optionnels",
                nom,
                credits,
                track=track,
                option_name=option,
                description=_CONTENUS_GLID.get(nom) if track == "GLID" else None,
            )
            for option, lignes in _OPTIONS[track].items()
            for nom, credits in lignes
        ]
    return matieres
