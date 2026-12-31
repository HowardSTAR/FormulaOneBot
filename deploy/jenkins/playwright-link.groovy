// Controller startup hook. HTML Publisher normally obtains its sidebar link from
// the last successful run. A docs-only or CI-only run has no publisher marker.
import hudson.model.Action
import hudson.model.Job
import hudson.model.Run
import htmlpublisher.HtmlPublisherTarget
import jenkins.model.Jenkins
import jenkins.model.TransientActionFactory

class F1HubPlaywrightLink extends TransientActionFactory<Job> {
    @Override Class<Job> type() { Job.class }

    @Override Collection<? extends Action> createFor(Job job) {
        if (job.fullName != 'F1Hub-main') return []
        return links(job, job.lastSuccessfulBuild)
    }

    Collection<? extends Action> links(Job job, Run run) {
        if (!run) return []
        def markers = run.getActions(HtmlPublisherTarget.HTMLPublishedForProjectMarkerAction)
        if (markers.any { it.getHTMLTarget().reportName == 'Playwright' }) return []

        def target = new HtmlPublisherTarget('Playwright', 'reports/playwright', 'index.html', false, true, false)
        if (!target.getArchiveTarget(run).child('index.html').exists()) return []
        return [target.getProjectAction(job)]
    }
}

def factories = Jenkins.get().getExtensionList(TransientActionFactory.class)
if (!factories.any { it.class.name == F1HubPlaywrightLink.class.name }) {
    factories.add(new F1HubPlaywrightLink())
}
