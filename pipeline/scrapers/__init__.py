from pipeline.scrapers.careerjunction import CareerJunctionScraper
from pipeline.scrapers.careers24 import Careers24Scraper
from pipeline.scrapers.pnet import PnetScraper

SCRAPERS = {
    "careerjunction": CareerJunctionScraper,
    "pnet": PnetScraper,
    "careers24": Careers24Scraper,
}

__all__ = ["SCRAPERS", "CareerJunctionScraper", "PnetScraper", "Careers24Scraper"]
