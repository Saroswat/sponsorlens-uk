# SponsorLens UK

Paste a UK job advert and find out whether the employer holds a UK sponsor licence, with evidence, a confidence score and an indicative check of whether the role itself could be sponsored.

Work in progress (milestones 1-3 built; web app and deployment to come). See [SPEC.md](SPEC.md) for the specification and decisions, [CLAUDE.md](CLAUDE.md) for how to run and test it, and [evals/report.md](evals/report.md) for evaluation results.

Not legal or immigration advice. Holding a sponsor licence does not mean an employer is sponsoring a particular role.

## Data sources and licences

Contains public sector information licensed under the [Open Government Licence v3.0](https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/):

- Home Office, [Register of licensed sponsors: workers](https://www.gov.uk/government/publications/register-of-licensed-sponsors-workers)
- Home Office, [Immigration Rules Appendix Skilled Occupations](https://www.gov.uk/guidance/immigration-rules/immigration-rules-appendix-skilled-occupations) and [Appendix Skilled Worker](https://www.gov.uk/guidance/immigration-rules/immigration-rules-appendix-skilled-worker)
- Office for National Statistics, [SOC 2020 Volume 2: the coding index](https://www.ons.gov.uk/methodology/classificationsandstandards/standardoccupationalclassificationsoc/soc2020/soc2020volume2codingrulesandconventions)
- Companies House public data API
