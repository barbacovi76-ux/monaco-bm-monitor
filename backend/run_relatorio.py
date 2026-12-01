import sys, os
sys.path.insert(0, os.path.dirname(__file__))
from monitor import analisar_comparativo
import logging
logging.basicConfig(level=logging.INFO, format='%(asctime)s %(message)s')
analisar_comparativo()
