// ────────────────────────────────────────────────────────────────────────────
// Jenkinsfile — Autonomous AI QA Agent
// ────────────────────────────────────────────────────────────────────────────
// Requirements: Jenkins with Pipeline + Credentials plugins.
// Credentials needed:
//   - OPENAI_API_KEY   : Secret Text credential
//   - QA_TARGET_URL    : Secret Text (or override via build parameter)
//   - SLACK_WEBHOOK_URL: Secret Text (optional — Slack notifications)
// ────────────────────────────────────────────────────────────────────────────

pipeline {
    agent { label 'linux' }      // Use a node with Python 3.11+

    // ── Parameters (can be set at build time) ─────────────────────────────────
    parameters {
        string(
            name: 'TARGET_URL',
            defaultValue: '',
            description: 'Target URL to test (overrides QA_TARGET_URL credential)'
        )
        string(
            name: 'EXTRA_FLAGS',
            defaultValue: '--csrf-check --dark-mode --detect-overlaps',
            description: 'Extra CLI flags for qa-agent run'
        )
        booleanParam(
            name: 'TEST_LOGOUT',
            defaultValue: true,
            description: 'Enable logout / session timeout testing'
        )
    }

    // ── Nightly trigger ───────────────────────────────────────────────────────
    triggers {
        cron('H 2 * * *')         // Every night at ~02:xx
    }

    environment {
        OPENAI_API_KEY    = credentials('OPENAI_API_KEY')
        SLACK_WEBHOOK_URL = credentials('SLACK_WEBHOOK_URL')
        QA_TARGET_URL     = credentials('QA_TARGET_URL')
    }

    stages {
        // ── 1. Set up Python ──────────────────────────────────────────────────
        stage('Setup') {
            steps {
                sh '''
                    python3 -m venv .venv
                    .venv/bin/pip install --upgrade pip
                    .venv/bin/pip install -e ".[browser,pdf,perf]"
                    .venv/bin/python -m playwright install --with-deps chromium
                '''
            }
        }

        // ── 2. Build request.json ─────────────────────────────────────────────
        stage('Build Request') {
            steps {
                script {
                    def url = params.TARGET_URL ?: env.QA_TARGET_URL
                    def flags = []
                    if (params.TEST_LOGOUT) flags << '--test-logout --test-session-timeout'
                    writeFile file: 'request.json', text: """
{
  "url": "${url}",
  "application_name": "Jenkins Nightly QA",
  "environment": "QA",
  "security_authorized": true,
  "allow_active_security_probes": false,
  "csrf_check": true,
  "rate_limit_check": true,
  "file_upload_check": true,
  "detect_overlaps": true,
  "dark_mode_testing": true,
  "test_logout": ${params.TEST_LOGOUT ? 'true' : 'false'},
  "test_session_timeout": ${params.TEST_LOGOUT ? 'true' : 'false'},
  "test_keyboard_navigation": true
}
"""
                }
            }
        }

        // ── 3. Run QA Agent ───────────────────────────────────────────────────
        stage('Run QA Agent') {
            steps {
                // In single quotes the shell inserts the parameter, so its text is taken for arguments and not for commands.
                sh '''
                    .venv/bin/python -m qa_agent run request.json \
                        --output artifacts \
                        $EXTRA_FLAGS
                '''
            }
            post {
                always {
                    archiveArtifacts artifacts: 'artifacts/**', fingerprint: true
                    publishHTML(target: [
                        reportName : 'QA Report',
                        reportDir  : 'artifacts',
                        reportFiles: '*/report.html',
                        keepAll    : true
                    ])
                }
            }
        }

        // ── 4. JUnit results ──────────────────────────────────────────────────
        stage('Publish Results') {
            steps {
                junit allowEmptyResults: true, testResults: 'artifacts/*/junit.xml'
            }
        }
    }

    // ── Post-pipeline notifications ───────────────────────────────────────────
    post {
        failure {
            script {
                if (env.SLACK_WEBHOOK_URL) {
                    sh """
                        curl -s -X POST "${env.SLACK_WEBHOOK_URL}" \
                             -H "Content-Type: application/json" \
                             -d '{"text":":x: *Jenkins QA Nightly FAILED* — Build #${BUILD_NUMBER} on `${JOB_NAME}`"}'
                    """
                }
            }
        }
        success {
            echo 'QA Agent run completed successfully.'
        }
    }
}
