import { Select, type SelectProps } from '@/components/ui/Field'
import type { Resources } from '@/lib/onboardingApi'

const countryNames = new Intl.DisplayNames(['ru'], { type: 'region' })
export function proxyCountryLabel(code: string) {
  if (code === 'UNSPECIFIED' || !code) return 'GEO не задано'
  return `${countryNames.of(code) ?? code} (${code})`
}

export function ProxyCountrySelect({ resources, value = '', emptyLabel = 'Выберите страну прокси', ...props }: Omit<SelectProps, 'options' | 'value'> & { resources: Resources; value?: string; emptyLabel?: string }) {
  const countries = resources.proxyCountries ?? []
  const options = [{ value: '', label: emptyLabel }, ...countries.map(({ country, proxyCount }) => ({ value: country, label: `${proxyCountryLabel(country)} · прокси: ${proxyCount}` }))]
  if (value && !countries.some((row) => row.country === value)) options.push({ value, label: `${proxyCountryLabel(value)} · нет проверенных прокси` })
  return <Select {...props} value={value} options={options} />
}
