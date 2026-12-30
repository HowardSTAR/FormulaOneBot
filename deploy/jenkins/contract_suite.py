"""Run offline deployment contracts and publish their actual results to Jenkins."""
from pathlib import Path
import sys
import time
import unittest
from xml.etree import ElementTree as ET


class Results(unittest.TextTestResult):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.suite = ET.Element('testsuite', name='Jenkins')

    def startTest(self, test):
        super().startTest(test)
        self.started = time.monotonic()
        classname, _, name = test.id().rpartition('.')
        self.case = ET.SubElement(self.suite, 'testcase', classname=classname, name=name)

    def stopTest(self, test):
        self.case.set('time', f'{time.monotonic() - self.started:.3f}')
        super().stopTest(test)

    def addFailure(self, test, err):
        super().addFailure(test, err)
        ET.SubElement(self.case, 'failure').text = self.failures[-1][1]

    def addError(self, test, err):
        super().addError(test, err)
        ET.SubElement(self.case, 'error').text = self.errors[-1][1]

    def addSkip(self, test, reason):
        super().addSkip(test, reason)
        ET.SubElement(self.case, 'skipped', message=reason)

    def addSubTest(self, test, subtest, err):
        super().addSubTest(test, subtest, err)
        if err:
            ET.SubElement(self.case, 'failure').text = self._exc_info_to_string(err, subtest)


if __name__ == '__main__':
    tests = unittest.defaultTestLoader.discover(str(Path(__file__).parent))
    result = unittest.TextTestRunner(resultclass=Results, verbosity=2).run(tests)
    for key, value in [('tests', result.testsRun), ('errors', len(result.errors)),
                       ('failures', len(result.failures)), ('skipped', len(result.skipped))]:
        result.suite.set(key, str(value))
    ET.ElementTree(result.suite).write(sys.argv[1], encoding='utf-8', xml_declaration=True)
    sys.exit(0 if result.testsRun and result.wasSuccessful() else 1)
