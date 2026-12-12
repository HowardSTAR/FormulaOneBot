// One-time provisioning. The operator creates a private exchange directory
// before startup, then moves the new agent credentials to systemd credentials.
import hudson.model.Node
import hudson.slaves.DumbSlave
import hudson.slaves.JNLPLauncher
import jenkins.model.Jenkins
import org.jenkinsci.plugins.workflow.cps.CpsFlowDefinition
import org.jenkinsci.plugins.pipeline.modeldefinition.parser.Converter

def j = Jenkins.get()
def exchange = new File(j.rootDir, '.f1hub-provision')
if (!exchange.isDirectory()) return
def job = j.getItem('F1Hub-main')
assert job != null && !job.isBuilding()
def pipeline = new File('/opt/f1hub-ci/Jenkinsfile').getText('UTF-8')
assert Converter.scriptToPipelineDef(pipeline) != null
for (kind in ['build', 'release']) {
    def name = "f1hub-${kind}".toString()
    def node = j.getNode(name)
    if (node == null) {
        node = new DumbSlave(name, "/home/${name}/agent".toString(), new JNLPLauncher())
        node.setNumExecutors(1)
        node.setMode(Node.Mode.EXCLUSIVE)
        j.addNode(node)
    }
    assert node.getMode() == Node.Mode.EXCLUSIVE
    assert node.getRemoteFS() == "/home/${name}/agent".toString()
    new File(exchange, kind + '.key').text = node.toComputer().getJnlpMac()
}
j.setNumExecutors(0)
j.setLabelString('')
j.save()
job.setDefinition(new CpsFlowDefinition(pipeline, true))
job.save()
new File(exchange, 'ready').text = 'ok'
