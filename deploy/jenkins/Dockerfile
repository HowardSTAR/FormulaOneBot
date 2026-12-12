ARG JENKINS_IMAGE=jenkins/jenkins:lts-jdk21

FROM ${JENKINS_IMAGE}

USER root

RUN apt-get update \
    && apt-get install --yes --no-install-recommends \
       ca-certificates curl git openssh-client \
    && rm -rf /var/lib/apt/lists/*

USER jenkins

# Базовый набор ставится воспроизводимо при сборке образа.
COPY --chown=jenkins:jenkins plugins.txt /usr/share/jenkins/ref/plugins.txt
RUN jenkins-plugin-cli --plugin-file /usr/share/jenkins/ref/plugins.txt
