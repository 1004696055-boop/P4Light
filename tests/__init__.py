"""Never use a workstation's integration domains in the offline test suite."""
import os

os.environ.pop('P4LIGHT_SERVICE_DOMAIN', None)
os.environ.pop('P4LIGHT_AVATAR_HOSTS', None)
