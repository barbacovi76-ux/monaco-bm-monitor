import sys, os
sys.path.insert(0, os.path.dirname(__file__))
from alertas_criativos import rodar
import logging
logging.basicConfig(level=logging.INFO, format='%(asctime)s %(message)s')
rodar()
