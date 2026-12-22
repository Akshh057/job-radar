"""Tech vs everything else (sonar.fields), with the traps named in the spec."""
import pytest

from sonar.fields import OTHER, TECH, classify

TECH_TITLES = [
    "Software Engineer", "Senior Software Engineer II", "SDE-1", "SDE II (Backend)", "Backend Developer (Node.js)",
    "Frontend Engineer - React", "Full Stack Developer", "Fullstack Engineer (Python & React)", "Android Developer",
    "iOS Engineer", "Flutter Developer", "Mobile App Developer", "Java Developer", "Python Developer Intern",
    "Golang Engineer", ".NET Developer", "Senior C++ Engineer", "Data Scientist", "Senior Data Engineer",
    "Data Analyst", "Machine Learning Engineer", "ML Engineer - LLMs", "AI Engineer", "Applied Scientist",
    "Research Scientist, NLP", "Computer Vision Engineer", "Analytics Engineer", "BI Developer (Power BI)",
    "Business Intelligence Analyst", "QA Engineer", "SDET", "Automation Test Engineer", "Manual Tester",
    "Quality Assurance Analyst", "DevOps Engineer", "Site Reliability Engineer", "SRE II", "Cloud Engineer (AWS)",
    "Platform Engineer", "Infrastructure Engineer", "Security Engineer", "Cybersecurity Analyst",
    "SOC Analyst L1", "Penetration Tester", "Embedded Software Engineer", "Firmware Engineer",
    "Hardware Design Engineer", "VLSI Design Engineer", "ASIC Verification Engineer", "Physical Design Engineer",
    "FPGA Engineer", "Network Engineer", "System Administrator", "IT Support Engineer", "IT Executive",
    "Database Administrator", "Product Manager", "Senior Product Manager, Payments", "Associate Product Manager",
    "Product Owner", "Growth Product Manager", "Technical Program Manager", "UI/UX Designer", "Product Designer",
    "UX Researcher", "Engineering Manager", "Tech Lead - Backend", "Solutions Architect", "Software Architect",
    "VP Engineering", "Director of Engineering", "Head of Engineering", "Head of Data", "CTO",
    "Chief Technology Officer", "Founding Engineer", "Member of Technical Staff", "Engineer", "Senior Engineer",
    "Staff Engineer", "Salesforce Developer", "SAP ABAP Consultant", "Software Engineer - Sales Platform",
    "Software Engineer, Payments & Finance", "Technical Support Engineer", "IN_RBIN_Senior Software Engineer_Cloud",
    "Desarrollador Móvil Dart", "Desenvolvedor(a) Backend", "Développeur Full Stack", "Softwareentwickler (m/w/d)",
]

OTHER_TITLES = [
    "Sales Engineer", "Senior Sales Engineer", "Presales Consultant", "Presales System Engineer (Remote: Marseille)",
    "Pre-Sales Solutions Architect", "Solutions Consultant", "Solution Consultant - APAC", "Solutions Engineer",
    "Technical Recruiter", "IT Recruiter", "Recruiter", "Talent Acquisition Specialist", "Business Analyst",
    "Senior Business Analyst - Banking", "Account Manager", "Key Account Manager", "Strategic Account Executive (UKI)",
    "Account Executive", "Business Development Executive", "Business Development Manager", "Inside Sales Associate",
    "Sales Development Representative", "Customer Success Manager", "Customer Support Executive",
    "Customer Service Representative", "Marketing Manager", "Digital Marketing Executive", "Product Marketing Manager",
    "Performance Marketing Specialist", "SEO Specialist", "Social Media Manager", "Content Writer", "Copywriter",
    "Graphic Designer", "Brand Manager", "Growth Manager", "Operations Manager", "Operations Executive",
    "Store Manager", "Retail Store Manager", "Supply Chain Analyst", "Logistics Coordinator", "Procurement Manager",
    "Finance Manager", "Financial Analyst", "Accountant", "Chartered Accountant", "Tax Associate", "Auditor",
    "Payroll Specialist", "HR Executive", "HR Business Partner", "People Operations Manager", "Legal Counsel",
    "Compliance Officer", "Office Administrator", "Executive Assistant", "Data Entry Operator",
    "Management Consultant", "Strategy Consultant", "Chief of Staff", "Founder's Office Associate",
    "Mechanical Engineer", "Civil Engineer", "Site Engineer", "Electrical Engineer", "Service Engineer",
    "Maths Tutor", "Teacher", "Medical Representative", "Relationship Manager", "Telecaller", "Delivery Executive",
    "AI Trainer - Writing", "Partnerships Manager", "Event Manager", "Technical Writer", "Sales Manager (Cloud & DevOps)",
]


@pytest.mark.parametrize("title", TECH_TITLES)
def test_tech_titles(title):
    assert classify(title) == TECH, title


@pytest.mark.parametrize("title", OTHER_TITLES)
def test_other_titles(title):
    assert classify(title) == OTHER, title


def test_enough_cases():
    assert len(TECH_TITLES) + len(OTHER_TITLES) >= 60


SOFTWARE_POST = ("You will build backend services in Python and Go, design APIs and microservices on AWS, "
                 "deploy with Docker and Kubernetes, and work with the engineering team in two-week sprints.")
STORE_POST = ("Run the store floor, hit monthly sales targets, manage inventory and footfall, train staff, "
              "and keep customers happy. Strong communication skills and retail experience needed.")


@pytest.mark.parametrize("title", ["Manager", "Senior Manager", "Project Manager", "Program Manager", "Associate",
                                   "Consultant", "Lead", "Intern"])
def test_ambiguous_titles_follow_the_description(title):
    assert classify(title, SOFTWARE_POST) == TECH
    assert classify(title, STORE_POST) == OTHER
    assert classify(title) == OTHER  # nothing to go on: not tech


def test_role_category_only_nudges():
    assert classify("Manager", "", "software") == OTHER  # a guess alone isn't enough
    assert classify("Manager", SOFTWARE_POST, "sales") == TECH
    assert classify("Sales Engineer", SOFTWARE_POST, "software") == OTHER  # traps win over everything


def test_engineer_with_other_discipline_uses_context():
    assert classify("Design Engineer", "AutoCAD drawings of gearbox parts for the manufacturing plant") == OTHER
    assert classify("Prompt Engineer", SOFTWARE_POST) == TECH


# ---------------------------------------------------------------- stored field, /jobs filter, profile choice

def test_backfill_jobs_filter_and_profile_choice():
    from fastapi.testclient import TestClient

    from sonar import fields, matching
    from sonar.db import session_scope
    from sonar.models import Job, Profile
    from sonar.web.app import create_app
    from tests.factories import make_job, make_student

    dev = make_job(url="https://www.linkedin.com/posts/dev-1", title="Backend Developer", role_category="software")
    rep = make_job(url="https://www.linkedin.com/posts/bd-1", title="Business Development Executive",
                   role_category="sales")
    with session_scope() as s:
        assert fields.backfill(s) == 2
    with session_scope() as s:
        assert s.get(Job, dev).field == TECH and s.get(Job, rep).field == OTHER
        assert fields.backfill(s) == 0

    client = TestClient(create_app())
    tech_page = client.get("/jobs?field=tech").text
    other_page = client.get("/jobs?field=other").text
    assert "Backend Developer" in tech_page and "Business Development Executive" not in tech_page
    assert "Business Development Executive" in other_page and "Backend Developer" not in other_page
    assert '<option value="tech">All tech</option>' in client.get("/jobs").text

    uid = make_student()
    with session_scope() as s:
        p = s.get(Profile, uid)
        p.job_field = TECH
        assert matching.score(s.get(Job, rep), p).blocked == "tech jobs only"
        assert matching.score(s.get(Job, dev), p).blocked != "tech jobs only"
