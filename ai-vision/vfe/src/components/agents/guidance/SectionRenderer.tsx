import type { GuideSection } from "./types"
import { PrerequisitesSection } from "./PrerequisitesSection"
import { SetupStepsSection } from "./SetupStepsSection"
import { VerificationSection } from "./VerificationSection"

interface Props {
  section: GuideSection
  platformLabels?: Record<string, string>
}

export function SectionRenderer({ section, platformLabels }: Props) {
  switch (section.type) {
    case "prerequisites":
      return <PrerequisitesSection section={section} />
    case "setup_steps":
      return (
        <SetupStepsSection section={section} platformLabels={platformLabels} />
      )
    case "verification":
      return <VerificationSection section={section} />
    default:
      return null
  }
}
