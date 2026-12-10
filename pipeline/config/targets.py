"""Search targets: roles, seniority and locations."""
from __future__ import annotations

# Queries sent to each job board. Order matters: Phase 2 stops at the first 1-2 hits.
SEARCH_KEYWORDS: list[str] = [
    "junior developer",
    "graduate developer",
    "software intern",
    "junior software engineer",
    "junior cloud engineer",
    "junior data engineer",
    "junior database administrator",
    "devops intern",
    "IT graduate programme",
    "IT learnership",
    "entry level developer",
    "entry level IT",
]

# Title must contain one of these to count as junior / graduate / intern.
SENIORITY_INCLUDE: list[str] = [
    "junior", "jnr", "jr ", "jr.", "graduate", "grad ", "intern", "internship",
    "entry level", "entry-level", "learnership", "trainee", "apprentice",
    "candidate", "in-service", "inservice", "yes programme", "yes4youth",
]

# Title containing any of these is rejected, even if it also says "junior".
SENIORITY_EXCLUDE: list[str] = [
    "senior", "snr", "principal", "lead ", " lead", "head of", "director",
    "architect", "manager", "intermediate", "mid-level", "mid level", "sr", "sr.",
    "expert", "experienced",
]

# Title must contain one of these when REQUIRE_ROLE_MATCH=true (keeps out nutritionists etc).
ROLE_KEYWORDS: list[str] = [
    "developer", "software", "engineer", "programmer", "devops", "cloud", "data",
    "database", "dba", "sql", "python", "c#", ".net", "java", "react", "full stack",
    "fullstack", "backend", "back-end", "frontend", "front-end", "web", "it ",
    " it", "ict", "information technology", "systems", "support", "integration",
    "ai ", "machine learning", "analyst", "qa", "tester", "network", "aws", "azure",
]

# Region -> (board slug used in URLs, aliases that may appear in a job's location text)
REGIONS: dict[str, dict] = {
    "gauteng": {
        "slug": "gauteng",
        "aliases": [
            "gauteng", "johannesburg", "joburg", "jhb", "sandton", "midrand", "centurion",
            "pretoria", "tshwane", "randburg", "germiston", "rosebank", "bryanston",
            "fourways", "rivonia", "sunninghill", "woodmead", "illovo", "parktown",
            "braamfontein", "melrose", "bedfordview", "edenvale", "kempton park",
            "isando", "boksburg", "benoni", "alberton", "roodepoort", "krugersdorp",
            "soweto", "tembisa", "kyalami", "lonehill", "hatfield", "menlyn",
            "irene", "vereeniging", "vanderbijlpark", "springs", "ekurhuleni",
            "waterfall", "houghton", "marshalltown", "auckland park", "northcliff",
            "silverton", "lynnwood", "brooklyn",
        ],
    },
    "durban": {
        "slug": "durban",
        "aliases": ["durban", "umhlanga", "westville", "pinetown", "la lucia", "berea", "ethekwini"],
    },
    "east-london": {"slug": "east-london", "aliases": ["east london", "buffalo city"]},
    "george": {"slug": "george", "aliases": ["george"]},
    "port-elizabeth": {
        "slug": "port-elizabeth",
        "aliases": ["port elizabeth", "gqeberha", "nelson mandela bay", "summerstrand"],
    },
}

REMOTE_MARKERS = ["remote", "work from home", "wfh", "hybrid"]

# Cities used to seed the general web search for company career pages.
DISCOVERY_CITIES: list[str] = [
    "Johannesburg", "Sandton", "Midrand", "Centurion", "Pretoria", "Randburg",
    "Germiston", "Rosebank", "Durban", "East London", "George", "Gqeberha",
]

# Plain keyword queries: DuckDuckGo's HTML endpoint returns ~nothing for quoted/OR queries.
# ATS-site queries are the highest-yield: they lead to public JSON job feeds.
DISCOVERY_QUERY_TEMPLATES: list[str] = [
    "site:boards.greenhouse.io {city}",
    "site:jobs.lever.co {city}",
    "{city} company careers graduate programme software site:co.za -jobs",
    "{city} careers junior developer internship site:co.za -jobs",
    "site:careers.smartrecruiters.com {city}",
]

# Aggregators we already cover (or must not scrape) - ignored by discovery.
AGGREGATOR_DOMAINS: list[str] = [
    "linkedin.com", "indeed.com", "pnet.co.za", "careerjunction.co.za", "careers24.com",
    "glassdoor.com", "jobmail.co.za", "gumtree.co.za", "facebook.com", "twitter.com",
    "x.com", "youtube.com", "instagram.com", "jooble.org", "adzuna.co.za",
    "careerjet.co.za", "joblife.co.za", "executiveplacements.com", "giraffe.co.za",
    "glassdoor.co.za", "simplyhired.com", "job-wise.co.za", "joblify.co.za", "setacareers.co.za",
    "studentroom.co.za", "ispanitheplug.co.za", "jobvine.co.za", "graduates24.com",
    "careersportal.co.za", "youthvillage.co.za", "za.talent.com", "jobrapido.com",
    "whatjobs.com", "jobted.co.za", "ziprecruiter.com", "bizcommunity.com", "salarycompare.co.za",
    "puffandpass.co.za", "govpage.co.za", "kazijobs.co.za", "jobsinsa.co.za", "afterschoolafrica.com",
]

# Hosted ATS platforms with public, scrape-friendly JSON feeds.
ATS_PATTERNS: dict[str, str] = {
    "greenhouse": r"(?:boards|job-boards)\.greenhouse\.io/([A-Za-z0-9_-]+)",
    "lever": r"jobs\.lever\.co/([A-Za-z0-9_-]+)",
    "smartrecruiters": r"(?:jobs|careers)\.smartrecruiters\.com/([A-Za-z0-9_-]+)",
}
