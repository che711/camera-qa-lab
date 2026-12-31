// Daily make hil on the computer of the stand. GitHub Actions cannot do it: it does not see the camera.
// The job takes this file and the code from the develop branch.
pipeline {
    agent any

    triggers {
        cron('0 8 * * *') // every day at 8 in the morning
    }

    options {
        disableConcurrentBuilds()
        // usually 10, the first time longer: it downloads Python packages and 100 MB of photos
        timeout(time: 30, unit: 'MINUTES')
        buildDiscarder(logRotator(numToKeepStr: '30'))
    }

    stages {
        stage('Python environment') {
            steps {
                // First of all: if a later step fails, the report must not be from the previous build.
                // out/started tells the folder of this run from the ones that came from git.
                sh 'rm -rf out && mkdir out && touch out/started'
                sh 'make install'
            }
        }
        stage('Firmware tests on the camera') {
            steps {
                sh 'make hil FIRMWARE="$JENKINS_HOME/p4-camera"'
            }
        }
    }

    post {
        always {
            // stdioRetention: otherwise Jenkins cuts the logs of passed tests to 1000 characters
            junit testResults: 'out/junit-hil.xml', allowEmptyResults: true, stdioRetention: 'all'
            sh '''
                if [ -d out/allure-hil ]; then make report; fi
                mkdir -p out/events
                find results/video out/events -maxdepth 1 -newer out/started \\
                    \\( -name '*_loss_only_test' -o -name '*_events_test' \\) -exec tar -czf out/run.tar.gz {} +
            '''
            archiveArtifacts artifacts: 'out/report/index.html, out/run.tar.gz', allowEmptyArchive: true
        }
        cleanup {
            // The run is in out/run.tar.gz, here the folders would pile up
            sh 'find results/video -mindepth 1 -maxdepth 1 -newer out/started -exec rm -r {} +'
        }
    }
}
