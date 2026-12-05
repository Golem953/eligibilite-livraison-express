<#
.SYNOPSIS
  Synchronise les fichiers .env.<environnement> avec les GitHub Environments du dépôt.

.DESCRIPTION
  Les valeurs sensibles (mots de passe, clés, URL qui contient un mot de passe) sont
  stockées en SECRETS d'Environment : chiffrés, jamais relisibles, utilisables seulement
  par un workflow GitHub Actions. Les autres valeurs sont des VARIABLES, relisibles.

  push : envoie le fichier local. Chaque clé sensible devient un secret ; si elle
         existait encore en variable (ancienne version du script), la variable est
         supprimée pour qu'aucune copie en clair ne reste sur GitHub.
  pull : réécrit le fichier local avec les variables. Un secret ne pouvant pas être
         relu, sa valeur locale est conservée ; s'il n'en a pas, la clé est écrite vide
         et signalée : la demander à l'équipe (gestionnaire de mots de passe).

  Voir README, « Variables d'environnement Docker ».
  Prérequis : gh (GitHub CLI) connecté avec un compte qui administre le dépôt.

.EXAMPLE
  .\scripts\env.ps1 pull production    # GitHub Environment "production" -> .env.prod
  .\scripts\env.ps1 push production    # .env.prod -> GitHub Environment "production" (le crée au besoin)

  Environments GitHub : development, test, production. Fichiers locaux : .env.dev,
  .env.test, .env.prod (mêmes suffixes que docker-compose.<dev|test|prod>.yml).
#>
param(
    [Parameter(Mandatory)][ValidateSet("pull", "push")][string]$Action,
    [Parameter(Mandatory)][ValidateSet("development", "test", "production")][string]$Environment
)

$ErrorActionPreference = "Stop"
$repo = "Golem953/eligibilite-livraison-express"
$suffix = @{ development = "dev"; test = "test"; production = "prod" }[$Environment]
$file = Join-Path (Split-Path $PSScriptRoot -Parent) ".env.$suffix"
# Clés sensibles : stockées en secrets, jamais en variables.
$sensitive = '(PASSWORD|SECRET|_KEY|API_KEYS)$|^TRAINING_SOURCE_URL$'
$utf8 = [Text.UTF8Encoding]::new($false)  # sans BOM : Compose lirait sinon un nom corrompu

function Read-EnvFile([string]$path) {
    $values = [ordered]@{}
    if (Test-Path $path) {
        foreach ($line in [IO.File]::ReadAllLines($path)) {
            if ($line -match '^\s*#' -or $line -notmatch '=') { continue }
            $name, $value = $line -split '=', 2
            $values[$name.Trim()] = $value
        }
    }
    return $values
}

function Invoke-Gh {
    gh @args
    if ($LASTEXITCODE -ne 0) { throw "Échec de : gh $args" }
}

if ($Action -eq "push") {
    $entries = Read-EnvFile $file
    if ($entries.Count -eq 0) { throw "$file introuvable ou vide." }
    Invoke-Gh api --method PUT "repos/$repo/environments/$Environment" --silent

    $secretNames = @($entries.Keys | Where-Object { $_ -match $sensitive })
    $variableNames = @($entries.Keys | Where-Object { $_ -notmatch $sensitive })
    $variablesFile = New-TemporaryFile
    $secretsFile = New-TemporaryFile
    try {
        [IO.File]::WriteAllLines($variablesFile.FullName, @($variableNames | ForEach-Object { "$_=$($entries[$_])" }), $utf8)
        [IO.File]::WriteAllLines($secretsFile.FullName, @($secretNames | ForEach-Object { "$_=$($entries[$_])" }), $utf8)
        if ($variableNames) { Invoke-Gh variable set --repo $repo --env $Environment --env-file $variablesFile.FullName }
        if ($secretNames) { Invoke-Gh secret set --repo $repo --env $Environment --env-file $secretsFile.FullName }
    }
    finally {
        Remove-Item $variablesFile.FullName, $secretsFile.FullName -Force  # le fichier des secrets ne reste pas sur le disque
    }

    $existing = (gh variable list --repo $repo --env $Environment --json name | Out-String | ConvertFrom-Json).name
    foreach ($name in $secretNames | Where-Object { $existing -contains $_ }) {
        Invoke-Gh variable delete $name --repo $repo --env $Environment
        Write-Host "Variable $name supprimée : la valeur n'existe plus qu'en secret."
    }
    Write-Host "$file envoyé dans '$Environment' : $($variableNames.Count) variables, $($secretNames.Count) secrets."
    return
}

# Formatage en PowerShell, pas en --jq : PowerShell 5.1 retire les guillemets passés à gh.
$variables = gh variable list --repo $repo --env $Environment --json name,value | Out-String | ConvertFrom-Json
if ($LASTEXITCODE -ne 0) { throw "Impossible de lire l'Environment $Environment." }
$secretNames = @((gh secret list --repo $repo --env $Environment --json name | Out-String | ConvertFrom-Json).name)
$local = Read-EnvFile $file

$lines = @($variables | ForEach-Object { "$($_.name)=$($_.value)" })
$missing = @()
foreach ($name in $secretNames | Where-Object { $_ }) {
    if ($local.Contains($name) -and $local[$name]) { $lines += "$name=$($local[$name])" }
    else { $lines += "$name="; $missing += $name }
}
if (-not $lines) { throw "L'Environment '$Environment' n'a aucune variable ni aucun secret." }
$header = "# Généré par scripts/env.ps1 depuis le GitHub Environment '$Environment'. Variables : modifier sur GitHub puis relancer pull. Secrets : jamais relisibles, valeur locale conservée."
[IO.File]::WriteAllLines($file, @($header) + @($lines | Sort-Object), $utf8)
Write-Host "$file écrit ($(@($variables).Count) variables, $($secretNames.Count) secrets)."
if ($missing) {
    Write-Warning "Secrets sans valeur locale, à renseigner dans $file : $($missing -join ', ')"
}
