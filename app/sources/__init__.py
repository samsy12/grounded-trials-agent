"""Clients for the public data sources the agent is allowed to use."""

from .clinicaltrials import ClinicalTrialsClient, normalize_study
from .http import HttpClient
from .pubmed import PubMedClient, parse_pubmed_xml

__all__ = ["ClinicalTrialsClient", "HttpClient", "PubMedClient", "normalize_study", "parse_pubmed_xml"]
