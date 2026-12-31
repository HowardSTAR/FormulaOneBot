// The installed job uses this trusted definition from /opt/f1hub-ci/Jenkinsfile.
// Only main is checked out; pull requests and other branches never deploy.
pipeline {
    agent { label 'f1hub-build' }
    options {
        buildDiscarder(logRotator(numToKeepStr: '10', artifactNumToKeepStr: '10', removeLastBuild: true))
        disableConcurrentBuilds()
        skipDefaultCheckout(true)
        timeout(time: 90, unit: 'MINUTES')
        timestamps()
    }
    triggers {
        githubPush()
        // Scheduled runs build and test an isolated candidate; they never deploy.
        cron('TZ=Europe/Moscow\n0 9,21 * * *')
        // Recovery path if GitHub cannot deliver a webhook.
        pollSCM('H/5 * * * *')
    }
    environment {
        APP_IMAGE = "formulaonebot-ci:${BUILD_NUMBER}"
        CI_SCRIPTS = '/opt/f1hub-ci'
    }
    stages {
        stage('Checkout main') {
            steps {
                deleteDir()
                git branch: 'main', url: 'https://github.com/HowardSTAR/FormulaOneBot.git'
                sh 'mkdir -p reports .ci-data; git rev-parse HEAD > reports/commit.txt'
            }
        }
        stage('Build candidate') {
            steps { sh 'bash "$CI_SCRIPTS/run-ci.sh" build' }
        }
        stage('Frontend and game tests') {
            steps { sh 'bash "$CI_SCRIPTS/run-ci.sh" frontend' }
            post { always { junit allowEmptyResults: true, testResults: 'reports/frontend.xml,reports/game.xml' } }
        }
        stage('Python tests') {
            steps { sh 'bash "$CI_SCRIPTS/run-ci.sh" python' }
            post { always { junit allowEmptyResults: true, testResults: 'reports/pytest.xml' } }
        }
        stage('Isolated startup check') {
            steps { sh 'bash "$CI_SCRIPTS/run-ci.sh" smoke' }
        }
        stage('Playwright') {
            options { timeout(time: 20, unit: 'MINUTES') }
            steps {
                sh 'bash "$CI_SCRIPTS/run-ci.sh" playwright'
                script { env.PLAYWRIGHT_OK = 'yes' }
            }
            post {
                always {
                    script {
                        try {
                            // Keep the previous report if the browser runner never started.
                            if (fileExists('reports/playwright/index.html')) {
                                publishHTML(target: [
                                    reportName: 'Playwright', reportDir: 'reports/playwright',
                                    reportFiles: 'index.html', reportTitles: "Playwright #${env.BUILD_NUMBER}",
                                    keepAll: false, alwaysLinkToLastBuild: true, allowMissing: false
                                ])
                            }
                        } finally {
                            junit allowEmptyResults: false, testResults: 'reports/playwright.xml'
                        }
                    }
                }
            }
        }
        stage('Deploy verified image') {
            when {
                allOf {
                    expression { currentBuild.currentResult == 'SUCCESS' }
                    // A timer cause takes precedence even if triggers are coalesced.
                    not { triggeredBy 'TimerTrigger' }
                    anyOf {
                        triggeredBy 'GitHubPushCause'
                        triggeredBy 'SCMTrigger'
                    }
                }
            }
            steps {
                script {
                    if (env.PLAYWRIGHT_OK != 'yes') { error('Playwright did not complete successfully') }
                    def candidate = sh(returnStdout: true, script: 'bash "$CI_SCRIPTS/run-ci.sh" publish').trim()
                    if (candidate == 'superseded') {
                        writeFile file: 'reports/deployment.json', text: '{"status":"superseded"}'
                    } else {
                        if (!(candidate ==~ /[0-9a-f]{40} sha256:[0-9a-f]{64} sha256:[0-9a-f]{64}/)) {
                            error('Invalid candidate metadata')
                        }
                        def outcome = node('f1hub-release') {
                            withEnv(["CANDIDATE=${candidate}"]) {
                                int status = sh(returnStatus: true, script: '''
                                    printf '%s\\n' "$CANDIDATE" | ssh -T -o BatchMode=yes -o StrictHostKeyChecking=yes f1hub-release > deployment.json
                                ''')
                                return [status, readFile('deployment.json').trim()]
                            }
                        }
                        writeFile file: 'reports/deployment.json', text: outcome[1]
                        if (outcome[0] != 0 || !outcome[1]) { error('Release failed') }
                    }
                }
            }
        }
    }
    post {
        always {
            archiveArtifacts allowEmptyArchive: true, artifacts: 'reports/**/*', excludes: 'reports/playwright/**'
            script {
                // Delivery is auxiliary; keep test/deploy failures and propagate aborts.
                warnError(message: 'Не удалось отправить отчёт в Telegram; результаты проверок и развёртывания сохранены.', catchInterruptions: false) {
                    withCredentials([
                        string(credentialsId: 'ci-telegram-bot-token', variable: 'TELEGRAM_BOT_TOKEN'),
                        string(credentialsId: 'ci-telegram-admin-id', variable: 'TELEGRAM_CHAT_ID')
                    ]) {
                        withEnv(["CI_RESULT=${currentBuild.currentResult}", "CI_DURATION=${currentBuild.durationString}"]) {
                            sh 'bash "$CI_SCRIPTS/run-ci.sh" notify'
                        }
                    }
                }
            }
        }
        cleanup {
            sh 'bash "$CI_SCRIPTS/run-ci.sh" cleanup'
            deleteDir()
        }
    }
}
