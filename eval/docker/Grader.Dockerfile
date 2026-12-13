FROM python:3.11.11-slim-bookworm@sha256:081075da77b2b55c23c088251026fb69a7b2bf92471e491ff5fd75c192fd38e5
RUN apt-get update && apt-get install -y --no-install-recommends git && rm -rf /var/lib/apt/lists/*
COPY eval/docker/dev-requirements.txt /opt/reins-dev-requirements.txt
RUN pip install --no-cache-dir --only-binary=:all: -r /opt/reins-dev-requirements.txt \
  alabaster==0.7.13 babel==2.13.1 docutils==0.17.1 imagesize==1.4.1 Jinja2==3.0.3 MarkupSafe==2.1.3 \
  Pygments==2.17.2 snowballstemmer==2.2.0 requests==2.31.0 certifi==2024.7.4 charset-normalizer==3.3.2 idna==3.7 urllib3==2.2.2 \
  sphinxcontrib-applehelp==1.0.7 sphinxcontrib-devhelp==1.0.5 sphinxcontrib-htmlhelp==2.0.4 \
  sphinxcontrib-jsmath==1.0.1 sphinxcontrib-qthelp==1.0.6 sphinxcontrib-serializinghtml==1.1.9 numpy==1.24.4 pandas==1.5.3 scipy==1.10.1 python-dateutil==2.8.2 pytz==2023.3.post1 six==1.16.0 \
  dask==2023.5.0 click==8.1.7 cloudpickle==2.2.1 fsspec==2023.5.0 importlib-metadata==6.11.0 zipp==3.17.0 locket==1.0.0 partd==1.4.1 PyYAML==6.0.1 toolz==0.12.1
WORKDIR /opt/reins
COPY eval/*.py ./eval/
ENV HOME=/tmp/home PYTHONDONTWRITEBYTECODE=1 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 GIT_CONFIG_NOSYSTEM=1
USER 1000:1000
